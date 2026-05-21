"""Bridge the kernel runtime into the Antahkarana runtime responsibility map.

The kernel was built as a self-contained OS layer (slices 1-9). The
Antahkarana stack is SecondBrain's Vedic-inspired engineering layer for
runtime responsibilities (indriya / manas / buddhi / chitta / ahamkara /
prana / atman-as-Witness-Sakshi / sankalpa / karma / viveka / dhyana /
sabha / bhava_monitor). This module wires the two together so a kernel
:class:`Runner` does not run *alongside* the stack but *through* it:

* lifecycle events flow as :class:`Impulse`s into the stack so the
  Witness/Sakshi audit surface observes everything and karma
  (action+learning) receives a trace of every tool call
* input/output guardrails can be backed by viveka (ethics) so any
  rejection from viveka short-circuits the agent's reply
* multi-agent handoffs can post a sabha (consensus) impulse before
  switching, capturing the "council of agents" semantics that already
  exist in :mod:`brain.antahkarana.sabha`

The bridge stays decoupled from concrete handlers — it only needs the
stack's :meth:`AntahkaranaStack.send` method. Tests pass a
``FakeStack`` to verify the wiring without booting the real database.

Example::

    from brain.antahkarana.stack import AntahkaranaStack
    from brain.kernel.antahkarana_bridge import (
        AntahkaranaHooks,
        viveka_input_guardrail,
    )
    from brain.kernel import RunnerConfig

    stack = AntahkaranaStack(db_path)
    config = RunnerConfig(hooks=AntahkaranaHooks(stack))
    agent = AgentDefinition(
        name="research",
        input_guardrails=[viveka_input_guardrail(stack)],
    )
    result = await Runner.run(agent, "...", model_call_fn=fn, config=config)
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from brain.antahkarana.contracts import (
    Guna,
    Impression,
    Impulse,
    LayerID,
    Vritti,
    layer_display_name,
    layer_runtime_responsibility,
)
from brain.kernel.guardrails import (
    GuardrailResult,
    InputGuardrail,
    OutputGuardrail,
)
from brain.kernel.handoff import Handoff
from brain.kernel.lifecycle import RunHooks
from brain.kernel.run_context import RunContext

__all__ = [
    "AntahkaranaHooks",
    "StackLike",
    "sabha_consensus_guardrail",
    "viveka_input_guardrail",
    "viveka_output_guardrail",
    "wrap_handoff_with_sabha_consensus",
]


class StackLike(Protocol):
    """Minimal antahkarana-stack interface the bridge depends on."""

    def send(self, impulse: Impulse, ctx: Any = None) -> Impression: ...


# ---------------------------------------------------------------------------
# Lifecycle → Impulse hooks
# ---------------------------------------------------------------------------


class AntahkaranaHooks(RunHooks):
    """:class:`RunHooks` subclass that emits :class:`Impulse`s into a stack.

    Every kernel lifecycle moment is published as an impulse so the
    rest of the runtime responsibility map can observe and react:

    * ``on_run_start`` → ``Impulse(source=INDRIYA, target=MANAS, kind="run_start")``
    * ``on_agent_start`` → ``Impulse(source=AHAMKARA, target=MANAS, kind="agent_start")``
    * ``on_llm_start/end`` → ``Impulse(source=BUDDHI, target=ATMAN, kind="llm_call")``
      where ``ATMAN`` is the compatibility id for Witness/Sakshi audit
    * ``on_tool_start/end`` → ``Impulse(source=KARMA, target=ATMAN, kind="tool_call")``
      for action-ledger events observed by Witness/Sakshi
    * ``on_handoff`` → ``Impulse(source=SABHA, target=MANAS, kind="handoff")``
    * ``on_guardrail_tripped`` → ``Impulse(source=VIVEKA, target=ATMAN, kind="guardrail_trip")``
    * ``on_run_end`` → ``Impulse(source=ATMAN, target=CHITTA, kind="run_end")``

    Source/target assignments mirror the stack's natural flow: the
    layer most likely to *originate* a kind of signal is the source,
    and the layer that should audit, witness, or consume it is the target.
    Tests can pass a custom routing table via ``targets`` to override.

    Impulses are emitted synchronously inside the async hook (the
    stack's ``send()`` is sync). Per-hook failures are logged but do
    not bubble up — the stack is best-effort observation, not gating.
    """

    DEFAULT_ROUTING: dict[str, tuple[LayerID, LayerID, Vritti]] = {
        "run_start": (LayerID.INDRIYA, LayerID.MANAS, Vritti.PRAMANA),
        "run_end": (LayerID.ATMAN, LayerID.CHITTA, Vritti.SMRITI),
        "agent_start": (LayerID.AHAMKARA, LayerID.MANAS, Vritti.PRAMANA),
        "agent_end": (LayerID.AHAMKARA, LayerID.CHITTA, Vritti.SMRITI),
        "llm_start": (LayerID.BUDDHI, LayerID.ATMAN, Vritti.VIKALPA),
        "llm_end": (LayerID.BUDDHI, LayerID.ATMAN, Vritti.PRAMANA),
        "tool_start": (LayerID.KARMA, LayerID.ATMAN, Vritti.VIKALPA),
        "tool_end": (LayerID.KARMA, LayerID.ATMAN, Vritti.PRAMANA),
        "handoff": (LayerID.SABHA, LayerID.MANAS, Vritti.PRAMANA),
        "guardrail_trip": (LayerID.VIVEKA, LayerID.ATMAN, Vritti.VIPARYAYA),
    }

    def __init__(
        self,
        stack: StackLike,
        *,
        targets: dict[str, tuple[LayerID, LayerID, Vritti]] | None = None,
        guna: Guna = Guna.RAJAS,
        suppress_errors: bool = True,
    ) -> None:
        self.stack = stack
        self.routing = dict(self.DEFAULT_ROUTING)
        if targets:
            self.routing.update(targets)
        self.guna = guna
        self.suppress_errors = suppress_errors
        self.emitted: list[Impression] = []  # latest impressions for tests

    def _emit(
        self,
        kind: str,
        ctx: RunContext,
        payload: dict[str, Any],
    ) -> Impression | None:
        route = self.routing.get(kind)
        if route is None:
            return None
        source, target, vritti = route
        route_payload = {
            **payload,
            "runtime_route": {
                "source": source.value,
                "source_display_name": layer_display_name(source),
                "target": target.value,
                "target_display_name": layer_display_name(target),
                "target_runtime_responsibility": layer_runtime_responsibility(target),
            },
        }
        impulse = Impulse(
            source=source,
            target=target,
            kind=kind,
            payload=route_payload,
            trace_id=ctx.trace_id,
            vritti=vritti,
            guna=self.guna,
        )
        try:
            impression = self.stack.send(impulse, ctx)
        except Exception:
            if not self.suppress_errors:
                raise
            return None
        self.emitted.append(impression)
        return impression

    async def on_run_start(self, ctx, agent_name, input):
        self._emit("run_start", ctx, {"agent": agent_name, "input": str(input)[:1000]})

    async def on_run_end(self, ctx, agent_name, output):
        self._emit("run_end", ctx, {"agent": agent_name, "output": str(output)[:1000]})

    async def on_agent_start(self, ctx, agent_name):
        self._emit("agent_start", ctx, {"agent": agent_name})

    async def on_agent_end(self, ctx, agent_name, output):
        self._emit("agent_end", ctx, {"agent": agent_name, "output": str(output)[:1000]})

    async def on_llm_start(self, ctx, agent_name, system_prompt, input_items):
        self._emit(
            "llm_start",
            ctx,
            {"agent": agent_name, "item_count": len(input_items)},
        )

    async def on_llm_end(self, ctx, agent_name, response):
        usage = getattr(response, "usage", None)
        self._emit(
            "llm_end",
            ctx,
            {
                "agent": agent_name,
                "input_tokens": getattr(usage, "input_tokens", 0) if usage else 0,
                "output_tokens": getattr(usage, "output_tokens", 0) if usage else 0,
            },
        )

    async def on_tool_start(self, ctx, agent_name, tool_name, tool_args, call_id=None):
        payload = {"agent": agent_name, "tool": tool_name, "arg_keys": sorted(tool_args)}
        if call_id is not None:
            payload["call_id"] = call_id
        self._emit("tool_start", ctx, payload)

    async def on_tool_end(self, ctx, agent_name, tool_name, result, call_id=None):
        payload = {"agent": agent_name, "tool": tool_name, "result_summary": str(result)[:200]}
        if call_id is not None:
            payload["call_id"] = call_id
        self._emit("tool_end", ctx, payload)

    async def on_handoff(self, ctx, from_agent, to_agent):
        self._emit("handoff", ctx, {"from": from_agent, "to": to_agent})

    async def on_guardrail_tripped(self, ctx, agent_name, guardrail_name, output_info):
        self._emit(
            "guardrail_trip",
            ctx,
            {
                "agent": agent_name,
                "guardrail": guardrail_name,
                "info": output_info if isinstance(output_info, dict) else str(output_info)[:200],
            },
        )


# ---------------------------------------------------------------------------
# Viveka-backed guardrails (ethics layer)
# ---------------------------------------------------------------------------


def viveka_input_guardrail(
    stack: StackLike,
    *,
    name: str = "viveka_input",
    rejection_outcomes: frozenset[str] = frozenset({"rejected"}),
) -> InputGuardrail:
    """Build an :class:`InputGuardrail` that defers to the viveka layer.

    Sends an ``Impulse(target=VIVEKA, kind="input_check")`` carrying
    the agent name and raw payload. Trips the kernel guardrail when
    viveka's :class:`Impression.outcome` is in ``rejection_outcomes``
    (defaults to ``{"rejected"}`` only — viveka's ``"deferred"`` and
    ``"transformed"`` outcomes are *not* rejections).
    """

    def _fn(ctx: RunContext, agent_name: str, payload: Any) -> GuardrailResult:
        impression = stack.send(
            Impulse(
                source=LayerID.MANAS,
                target=LayerID.VIVEKA,
                kind="input_check",
                payload={"agent": agent_name, "input": str(payload)[:4000]},
                trace_id=ctx.trace_id,
                vritti=Vritti.PRAMANA,
            ),
            ctx,
        )
        tripped = impression.outcome in rejection_outcomes
        return GuardrailResult(
            tripwire_triggered=tripped,
            output_info={
                "viveka_outcome": impression.outcome,
                "viveka_residue": impression.residue,
                "viveka_confidence": impression.confidence,
            },
        )

    return InputGuardrail(fn=_fn, name=name, run_in_parallel=False)


def viveka_output_guardrail(
    stack: StackLike,
    *,
    name: str = "viveka_output",
    rejection_outcomes: frozenset[str] = frozenset({"rejected"}),
) -> OutputGuardrail:
    """Build an :class:`OutputGuardrail` that defers to viveka before reply."""

    def _fn(ctx: RunContext, agent_name: str, agent_output: Any) -> GuardrailResult:
        impression = stack.send(
            Impulse(
                source=LayerID.BUDDHI,
                target=LayerID.VIVEKA,
                kind="output_check",
                payload={"agent": agent_name, "output": str(agent_output)[:4000]},
                trace_id=ctx.trace_id,
                vritti=Vritti.PRAMANA,
            ),
            ctx,
        )
        tripped = impression.outcome in rejection_outcomes
        return GuardrailResult(
            tripwire_triggered=tripped,
            output_info={
                "viveka_outcome": impression.outcome,
                "viveka_residue": impression.residue,
                "viveka_confidence": impression.confidence,
            },
        )

    return OutputGuardrail(fn=_fn, name=name)


# ---------------------------------------------------------------------------
# Sabha-backed consensus guardrail / handoff wrapper
# ---------------------------------------------------------------------------


SabhaPredicate = Callable[[Impression], "bool | Awaitable[bool]"]
"""Maps a sabha impression to *should the action proceed*."""


def sabha_consensus_guardrail(
    stack: StackLike,
    *,
    kind: str = "consensus_check",
    name: str = "sabha_consensus",
    accept_when: SabhaPredicate | None = None,
) -> InputGuardrail:
    """Input guardrail that asks sabha (the council) before proceeding.

    Useful for high-stakes agents that should not act on a request
    without multi-perspective review. By default the guardrail trips
    when sabha returns ``outcome != "accepted"``; pass an explicit
    ``accept_when`` predicate to override (e.g. require a confidence
    threshold).
    """

    def _fn(ctx: RunContext, agent_name: str, payload: Any) -> GuardrailResult:
        impression = stack.send(
            Impulse(
                source=LayerID.MANAS,
                target=LayerID.SABHA,
                kind=kind,
                payload={"agent": agent_name, "request": str(payload)[:4000]},
                trace_id=ctx.trace_id,
                vritti=Vritti.VIKALPA,
            ),
            ctx,
        )
        if accept_when is not None:
            accepted = accept_when(impression)
            if inspect.isawaitable(accepted):
                raise RuntimeError(
                    "sabha_consensus_guardrail predicate cannot be async; "
                    "use a sync predicate or wrap an async caller via a thread"
                )
            tripped = not bool(accepted)
        else:
            tripped = impression.outcome != "accepted"
        return GuardrailResult(
            tripwire_triggered=tripped,
            output_info={
                "sabha_outcome": impression.outcome,
                "sabha_confidence": impression.confidence,
                "sabha_residue": impression.residue,
            },
        )

    return InputGuardrail(fn=_fn, name=name, run_in_parallel=False)


def wrap_handoff_with_sabha_consensus(
    handoff: Handoff,
    stack: StackLike,
    *,
    require_outcome: str = "accepted",
) -> Handoff:
    """Return a :class:`Handoff` whose ``is_enabled`` defers to sabha.

    Each turn the kernel asks ``stack.send(Impulse(target=SABHA,
    kind="handoff_consent", payload={from, to}))`` and the handoff is
    available to the LLM only when sabha's outcome matches
    ``require_outcome``. This makes the *act of delegating* a
    governed decision, not a free-for-all.
    """
    previous_enabled = handoff.is_enabled

    def _is_enabled(ctx: RunContext, current_agent: str) -> bool:
        # First honour any prior is_enabled gate.
        if isinstance(previous_enabled, bool):
            if not previous_enabled:
                return False
        else:
            prior = previous_enabled(ctx, current_agent)
            if inspect.isawaitable(prior):
                raise RuntimeError(
                    "sabha wrap cannot await async upstream is_enabled; "
                    "wrap a sync predicate or rebuild the handoff."
                )
            if not bool(prior):
                return False

        impression = stack.send(
            Impulse(
                source=LayerID.MANAS,
                target=LayerID.SABHA,
                kind="handoff_consent",
                payload={"from": current_agent, "to": handoff.agent_name},
                trace_id=ctx.trace_id,
                vritti=Vritti.VIKALPA,
            ),
            ctx,
        )
        return impression.outcome == require_outcome

    handoff.is_enabled = _is_enabled
    return handoff
