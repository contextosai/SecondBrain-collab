"""Bridge the kernel :class:`RunBudget` and the prana energy layer.

The prana layer (:mod:`brain.antahkarana.prana`) is SecondBrain's
runtime-energy substrate — it tracks how much "vital energy" the
system is spending on the current line of action and balances
attention across competing impulses. It already ships a one-way
adapter, :class:`brain.antahkarana.prana.BudgetBridge`, that reads
from a kernel :class:`RunContext` to derive a snapshot.

This module closes the loop in the opposite direction: it exposes a
:class:`PranaBudgetHooks` :class:`RunHooks` subclass that **emits
prana impulses** as the budget changes and **vetoes further work**
when prana reports cognitive overload. The bridge is intentionally
permissive — if the prana stack is absent, hooks are no-ops.

Three knobs:

* ``low_budget_threshold`` — when the remaining tool-call budget
  drops below this fraction, an ``Impulse(target=PRANA,
  kind="low_budget")`` is emitted so prana can adjust load.
* ``overload_callback`` — sync callable invoked with the budget
  snapshot whenever the kernel budget is exceeded. Default is a
  WARN log.
* ``emit_on_each_tool`` — when True (default), every tool end emits
  an energy-cost impulse so the prana ledger gets per-call detail.

Example::

    from brain.antahkarana.stack import AntahkaranaStack
    from brain.kernel.prana_budget import PranaBudgetHooks
    from brain.kernel import RunnerConfig

    stack = AntahkaranaStack(db_path)
    config = RunnerConfig(
        hooks=PranaBudgetHooks(stack, low_budget_threshold=0.2)
    )
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, Protocol

from brain.antahkarana.contracts import Guna, Impression, Impulse, LayerID, Vritti
from brain.kernel.lifecycle import RunHooks
from brain.kernel.run_context import RunBudget, RunContext

__all__ = [
    "PranaBudgetHooks",
    "PranaStackLike",
    "make_prana_budget_bridge",
]


log = logging.getLogger(__name__)


class PranaStackLike(Protocol):
    """Minimum interface for emitting impulses to the prana layer."""

    def send(self, impulse: Impulse, ctx: Any = None) -> Impression: ...


def make_prana_budget_bridge(ctx: RunContext) -> Any:
    """Build the existing prana :class:`BudgetBridge` from a kernel ctx.

    Wraps the import so callers don't need to know the prana package
    layout. Returns the bridge attached to *ctx*'s budget; consumers
    on the prana side can poll :meth:`BudgetBridge.snapshot` or
    :meth:`BudgetBridge.has_budget`.
    """
    from brain.antahkarana.prana.budget_bridge import BudgetBridge

    return BudgetBridge(kernel_ctx=ctx)


class PranaBudgetHooks(RunHooks):
    """:class:`RunHooks` that mirror kernel budget changes into prana.

    The hook does three things:

    1. On every ``on_tool_end``, emits an ``Impulse(target=PRANA,
       kind="energy_cost")`` carrying the latency and call counter
       so prana can update its load model.
    2. After each tool end (and on run end) checks whether the
       remaining tool-call budget has fallen below
       ``low_budget_threshold``; if so emits ``kind="low_budget"``.
    3. If the budget is fully exceeded, fires ``overload_callback``
       (default: WARN log) so the operator surface can act.

    None of these mutate the kernel run — prana feedback is
    advisory. To actually halt the run on overload, layer this hook
    behind a :class:`RunErrorHandlers.budget_exhausted` handler that
    inspects prana's response.
    """

    def __init__(
        self,
        stack: PranaStackLike | None,
        *,
        low_budget_threshold: float = 0.15,
        emit_on_each_tool: bool = True,
        overload_callback: Callable[[RunBudget], None] | None = None,
        guna: Guna = Guna.RAJAS,
        suppress_errors: bool = True,
    ) -> None:
        if not 0.0 <= low_budget_threshold <= 1.0:
            raise ValueError("low_budget_threshold must be in [0, 1]")
        self.stack = stack
        self.low_budget_threshold = low_budget_threshold
        self.emit_on_each_tool = emit_on_each_tool
        self.overload_callback = overload_callback or self._default_overload
        self.guna = guna
        self.suppress_errors = suppress_errors
        self._warned_low: bool = False  # only emit low_budget impulse once per run
        self._warned_overload: bool = False

    # -- helpers --------------------------------------------------------------

    @staticmethod
    def _default_overload(budget: RunBudget) -> None:
        log.warning(
            "prana_budget: kernel RunBudget exhausted "
            "(tool_calls=%d/%d, latency=%.0fms/%dms, cost=%.2f/%.2f)",
            budget.tool_calls_used,
            budget.max_tool_calls,
            budget.latency_ms_used,
            budget.max_latency_ms,
            budget.cost_usd_cents_used,
            budget.max_cost_usd_cents,
        )

    def _emit(self, ctx: RunContext, kind: str, payload: dict[str, Any]) -> None:
        if self.stack is None:
            return
        try:
            self.stack.send(
                Impulse(
                    source=LayerID.KARMA,
                    target=LayerID.PRANA,
                    kind=kind,
                    payload=payload,
                    trace_id=ctx.trace_id,
                    vritti=Vritti.PRAMANA,
                    guna=self.guna,
                ),
                ctx,
            )
        except Exception:
            if not self.suppress_errors:
                raise
            log.debug("prana_budget: stack.send failed (suppressed)", exc_info=True)

    def _check_pressure(self, ctx: RunContext) -> None:
        budget = ctx.budget
        if budget.budget_exceeded() and not self._warned_overload:
            self._warned_overload = True
            try:
                self.overload_callback(budget)
            except Exception:
                if not self.suppress_errors:
                    raise
                log.debug("prana_budget: overload_callback failed", exc_info=True)
            self._emit(
                ctx,
                "budget_exhausted",
                {
                    "tool_calls_used": budget.tool_calls_used,
                    "max_tool_calls": budget.max_tool_calls,
                    "cost_used": budget.cost_usd_cents_used,
                },
            )
            return
        max_calls = budget.max_tool_calls
        if max_calls <= 0:
            return
        remaining_fraction = budget.remaining_tool_calls() / max_calls
        if remaining_fraction <= self.low_budget_threshold and not self._warned_low:
            self._warned_low = True
            self._emit(
                ctx,
                "low_budget",
                {
                    "remaining_fraction": remaining_fraction,
                    "remaining_calls": budget.remaining_tool_calls(),
                    "max_tool_calls": max_calls,
                },
            )

    # -- hook overrides -------------------------------------------------------

    async def on_run_start(self, ctx, agent_name, input):
        self._warned_low = False
        self._warned_overload = False

    async def on_tool_end(self, ctx, agent_name, tool_name, result, call_id=None):
        if self.emit_on_each_tool:
            self._emit(
                ctx,
                "energy_cost",
                {
                    "agent": agent_name,
                    "tool": tool_name,
                    "tool_calls_used": ctx.budget.tool_calls_used,
                    "latency_ms_used": ctx.budget.latency_ms_used,
                },
            )
        self._check_pressure(ctx)

    async def on_run_end(self, ctx, agent_name, output):
        self._check_pressure(ctx)
        self._emit(
            ctx,
            "run_complete",
            {
                "agent": agent_name,
                "tool_calls_used": ctx.budget.tool_calls_used,
                "latency_ms_used": ctx.budget.latency_ms_used,
                "cost_usd_cents_used": ctx.budget.cost_usd_cents_used,
            },
        )
