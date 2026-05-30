"""One-call setup that wires the kernel into the Antahkarana stack.

Slice 10 added the bridge modules — :class:`AntahkaranaHooks`,
:class:`KarmaRecordingHooks`, :class:`PranaBudgetHooks`,
:func:`viveka_input_guardrail`, etc. — each useful on its own, but a
user who wants the *typical* "kernel + cognitive stack + karma log"
setup still has to import five modules and assemble a
:class:`HookChain` by hand. This module gives them the one-liner:

::

    from brain.kernel.bootstrap import KernelBootstrap

    boot = KernelBootstrap.create(db_path)
    config = boot.runner_config(low_budget_threshold=0.2)
    agent = AgentDefinition(
        name="research",
        input_guardrails=[boot.viveka_input_guardrail()],
    )
    result = await Runner.run(agent, "...", model_call_fn=fn, config=config)

The bootstrap is intentionally additive: every layer is optional, the
test fakes from the slice-10 suites still work via the same shape,
and the constructor accepts a pre-built stack/ledger for callers who
already manage those.

If the antahkarana DB isn't reachable (read-only filesystem, missing
config, etc.) :meth:`KernelBootstrap.create` falls back to a no-op
shell so kernel agents keep working — observability degrades to
nothing rather than blocking the run.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from brain.kernel.agent_as_tool import AGENT_GRAPH_STORE_KEY
from brain.kernel.agent_graph_store import AgentGraphStore, SQLiteAgentGraphStore
from brain.kernel.antahkarana_bridge import (
    AntahkaranaHooks,
    sabha_consensus_guardrail,
    viveka_input_guardrail,
    viveka_output_guardrail,
    wrap_handoff_with_sabha_consensus,
)
from brain.kernel.handoff import Handoff
from brain.kernel.karma_session import KarmaRecordingHooks, record_run_to_karma
from brain.kernel.lifecycle import HookChain, RunHooks
from brain.kernel.prana_budget import PranaBudgetHooks
from brain.kernel.run_context import RunContext
from brain.kernel.runner import RunnerConfig

__all__ = ["KernelBootstrap"]


log = logging.getLogger(__name__)


@dataclass
class KernelBootstrap:
    """Bundled stack + ledger + hook factories for a kernel + antahkarana setup.

    Build via :meth:`create` (handles DB initialisation gracefully) or
    pass an existing ``stack`` / ``ledger`` to construct directly.
    Either field can be ``None`` — corresponding hooks become no-ops.
    """

    stack: Any = None
    ledger: Any = None
    graph_store: AgentGraphStore | None = None

    # Wave 5A — reversibility wiring. Populated by ``create(enable_reversibility=True)``.
    # ``KernelBootstrap`` does not itself build a ToolExecutor; it *owns* these
    # objects and hands them to executor-construction sites via
    # :meth:`tool_executor_kwargs`. All ``None``/"off" by default = no change.
    mutation_store: Any = None
    reversibility_mode: str = "off"
    prior_value_capturer: Any = None

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------

    @classmethod
    def create(
        cls,
        db_path: str | Path,
        *,
        with_antahkarana: bool = True,
        with_karma: bool = True,
        suppress_init_errors: bool = True,
        policy_catalog: Any = None,
        decision_store: Any = None,
        memory_store: Any = None,
        llm_provider: Any = None,
        enable_karma_autotune_bridge: bool = False,
        agent_graph_store: AgentGraphStore | None = None,
        agent_graph_db_path: str | Path | None = None,
        enable_reversibility: bool = False,
        reversibility_mode: str = "observe",
        reversibility_db_path: str | Path | None = None,
    ) -> "KernelBootstrap":
        """Build a fully-wired bootstrap.

        ``with_antahkarana=False`` skips the cognitive stack;
        ``with_karma=False`` skips the karma ledger. Init failures
        (missing schema, locked DB) are logged and fall back to a
        no-op shell unless ``suppress_init_errors=False``.

        ``policy_catalog`` / ``decision_store`` / ``memory_store`` /
        ``llm_provider`` are passed through to
        :func:`brain.antahkarana.builder.build_stack` for callers that
        want to wire the cognitive stack against live SecondBrain
        services. Leaving them ``None`` still gives a populated
        12-layer stack — they only widen what individual layers can
        do.

        ``enable_karma_autotune_bridge`` flips the antahkarana
        :class:`AntahkaranaConfig.karma_autotune_bridge_enabled` flag
        for *both* the stack build and the karma ledger
        instantiation. Default is ``False`` (matches the system-wide
        default) — turn it on when running ``sb agent`` flows that
        should feed autotune ideas off regretted runs.

        ``agent_graph_store`` plugs in an explicit
        :class:`AgentGraphStore` instance; otherwise, when
        ``agent_graph_db_path`` is given a
        :class:`SQLiteAgentGraphStore` is opened there. Pass neither
        to skip the ledger entirely (default). When attached, the
        store is threaded into every :meth:`runner_config`-built ctx
        via :meth:`attach_to_ctx`, so :mod:`agent_as_tool` writes
        OPEN/CLOSED/FAILED/CANCELLED edges automatically.
        """
        from brain.antahkarana.config import AntahkaranaConfig

        ak_config = AntahkaranaConfig(
            karma_autotune_bridge_enabled=bool(enable_karma_autotune_bridge)
        )

        stack = None
        ledger = None
        if with_antahkarana:
            try:
                # Use the canonical builder so all 12 layers register.
                # The bare AntahkaranaStack(...) constructor leaves the
                # handler table empty, which makes viveka/sabha/prana
                # bridges silently see "no handler" rejections.
                from brain.antahkarana.builder import build_stack

                stack = build_stack(
                    str(db_path),
                    config=ak_config,
                    policy_catalog=policy_catalog,
                    decision_store=decision_store,
                    memory_store=memory_store,
                    llm_provider=llm_provider,
                )
            except Exception as exc:
                if suppress_init_errors:
                    log.warning(
                        "KernelBootstrap: antahkarana stack init failed (%s) — "
                        "falling back to no-op",
                        exc,
                    )
                else:
                    raise
        if with_karma:
            try:
                from brain.antahkarana.karma.ledger import KarmaLedger

                ledger = KarmaLedger(str(db_path), ak_config)
            except Exception as exc:
                if suppress_init_errors:
                    log.warning(
                        "KernelBootstrap: karma ledger init failed (%s) — falling back to no-op",
                        exc,
                    )
                else:
                    raise

        # Resolve the agent-graph store. Explicit instance > opened
        # SQLite path > nothing. Errors are downgraded to a warning so
        # the bootstrap stays usable when the ledger DB is unreachable.
        graph_store: AgentGraphStore | None = agent_graph_store
        if graph_store is None and agent_graph_db_path is not None:
            try:
                graph_store = SQLiteAgentGraphStore.open(agent_graph_db_path)
            except Exception as exc:
                if suppress_init_errors:
                    log.warning(
                        "KernelBootstrap: agent_graph_store init failed at %s (%s) — "
                        "ledger disabled for this run",
                        agent_graph_db_path,
                        exc,
                    )
                else:
                    raise

        # Wave 5A — optional reversibility wiring. Builds the mutation ledger
        # and a checkpoint-backed prior-value capturer; exposed to executor
        # construction sites via :meth:`tool_executor_kwargs`. Errors downgrade
        # to a warning (tracking disabled) so the bootstrap stays usable.
        mutation_store = None
        prior_value_capturer = None
        mode = "off"
        if enable_reversibility:
            try:
                from brain.kernel.reversibility import MutationStore
                from brain.mutation_checkpoints import CheckpointPriorValueCapturer

                store_path = reversibility_db_path or db_path
                mutation_store = MutationStore(store_path)
                prior_value_capturer = CheckpointPriorValueCapturer()
                mode = (
                    reversibility_mode
                    if reversibility_mode in {"observe", "enforce"}
                    else "observe"
                )
            except Exception as exc:
                if suppress_init_errors:
                    log.warning(
                        "KernelBootstrap: reversibility init failed (%s) — tracking disabled",
                        exc,
                    )
                else:
                    raise

        return cls(
            stack=stack,
            ledger=ledger,
            graph_store=graph_store,
            mutation_store=mutation_store,
            reversibility_mode=mode,
            prior_value_capturer=prior_value_capturer,
        )

    def tool_executor_kwargs(self) -> dict[str, Any]:
        """Return the reversibility kwargs to splat into a ``ToolExecutor(...)``.

        Empty when reversibility is off, so call sites can unconditionally do
        ``ToolExecutor(..., **boot.tool_executor_kwargs())`` without a guard.
        """
        if self.reversibility_mode == "off" or self.mutation_store is None:
            return {}
        return {
            "reversibility": self.reversibility_mode,
            "mutation_store": self.mutation_store,
            "prior_value_capturer": self.prior_value_capturer,
        }

    # ------------------------------------------------------------------
    # Hook chain factory
    # ------------------------------------------------------------------

    def hooks(
        self,
        *,
        low_budget_threshold: float = 0.15,
        emit_prana_on_each_tool: bool = True,
        extra: list[RunHooks] | None = None,
        agent_yaml_path: str | None = None,
    ) -> HookChain:
        """Build a :class:`HookChain` with whatever layers were attached.

        Order: antahkarana lifecycle → prana budget → karma recorder →
        user-supplied extras. Components corresponding to absent
        services (``stack=None`` / ``ledger=None``) are skipped.

        ``agent_yaml_path`` is forwarded to :class:`KarmaRecordingHooks`
        so kernel runs that originate from a YAML file route their
        regrets to the ``kernel_agent_prompt`` autotune lane with the
        correct mutation target.
        """
        chain: list[RunHooks] = []
        if self.stack is not None:
            chain.append(AntahkaranaHooks(self.stack))
            chain.append(
                PranaBudgetHooks(
                    self.stack,
                    low_budget_threshold=low_budget_threshold,
                    emit_on_each_tool=emit_prana_on_each_tool,
                )
            )
        if self.ledger is not None:
            chain.append(KarmaRecordingHooks(self.ledger, agent_yaml_path=agent_yaml_path))
        if extra:
            chain.extend(extra)
        return HookChain(chain)

    def runner_config(
        self,
        *,
        max_turns: int = 10,
        low_budget_threshold: float = 0.15,
        emit_prana_on_each_tool: bool = True,
        approvals: Any = None,
        approval_timeout_s: float | None = None,
        error_handlers: Any = None,
        extra_hooks: list[RunHooks] | None = None,
        agent_yaml_path: str | None = None,
    ) -> RunnerConfig:
        """Build a :class:`RunnerConfig` with the bundled hook chain attached.

        Other :class:`RunnerConfig` knobs pass through unchanged so
        callers can still customise approvals, error handlers, etc.
        ``agent_yaml_path`` flows to :class:`KarmaRecordingHooks` so
        kernel-side regrets can be routed by the autotune bridge to the
        right ``kernel_agent_prompt`` mutation target.
        """
        from brain.kernel.run_error_handlers import RunErrorHandlers

        return RunnerConfig(
            max_turns=max_turns,
            hooks=self.hooks(
                low_budget_threshold=low_budget_threshold,
                emit_prana_on_each_tool=emit_prana_on_each_tool,
                extra=extra_hooks,
                agent_yaml_path=agent_yaml_path,
            ),
            approvals=approvals,
            approval_timeout_s=approval_timeout_s,
            error_handlers=error_handlers or RunErrorHandlers(),
        )

    # ------------------------------------------------------------------
    # Guardrail + handoff convenience wrappers
    # ------------------------------------------------------------------

    def viveka_input_guardrail(self, *, name: str = "viveka_input"):
        """Return a viveka-backed input guardrail or ``None`` if no stack."""
        if self.stack is None:
            return None
        return viveka_input_guardrail(self.stack, name=name)

    def viveka_output_guardrail(self, *, name: str = "viveka_output"):
        """Return a viveka-backed output guardrail or ``None`` if no stack."""
        if self.stack is None:
            return None
        return viveka_output_guardrail(self.stack, name=name)

    def sabha_consensus_guardrail(self, *, name: str = "sabha_consensus"):
        """Return a sabha consensus guardrail or ``None`` if no stack."""
        if self.stack is None:
            return None
        return sabha_consensus_guardrail(self.stack, name=name)

    def wrap_handoff_with_consensus(self, handoff: Handoff) -> Handoff:
        """Wrap a handoff with sabha consensus when a stack is present.

        With no stack the handoff is returned unchanged so calling
        code does not have to branch on whether antahkarana is wired.
        """
        if self.stack is None:
            return handoff
        return wrap_handoff_with_sabha_consensus(handoff, self.stack)

    # ------------------------------------------------------------------
    # Convenience reporters
    # ------------------------------------------------------------------

    def record_run(self, ctx: Any, result: Any, **kwargs: Any):
        """Persist a finished :class:`RunResult` to the karma ledger if attached."""
        if self.ledger is None:
            return None
        return record_run_to_karma(self.ledger, ctx, result, **kwargs)

    @property
    def has_antahkarana(self) -> bool:
        return self.stack is not None

    @property
    def has_karma(self) -> bool:
        return self.ledger is not None

    @property
    def has_graph_store(self) -> bool:
        return self.graph_store is not None

    # ------------------------------------------------------------------
    # Runtime wiring helpers
    # ------------------------------------------------------------------

    def attach_to_ctx(self, ctx: RunContext) -> RunContext:
        """Install the bootstrap's :class:`AgentGraphStore` on *ctx*.

        Called right before :meth:`Runner.run` to surface the ledger
        to :mod:`agent_as_tool`. No-op if no store is attached.
        Returns ``ctx`` for chaining.

        The runner currently has no awareness of the graph store —
        the slot lives on :attr:`RunContext.metadata` and is read
        from agent_as_tool's tool boundary, mirroring the
        ``__emission_sink__`` plumbing pattern Wave 2 introduced.
        """
        if self.graph_store is not None:
            ctx.metadata[AGENT_GRAPH_STORE_KEY] = self.graph_store
        return ctx
