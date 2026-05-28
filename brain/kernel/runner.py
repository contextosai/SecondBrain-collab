"""Reference runner that drives an :class:`AgentDefinition` to completion.

This is a *minimal* loop wiring everything from earlier kernel slices
together. It stays provider-agnostic by delegating the actual model
call to a caller-supplied :class:`ModelCallFn`. A typical adapter
returns a :class:`ModelReply` carrying either a final-text message,
one-or-more tool calls, or a handoff request.

Loop shape per turn:

1. (first turn only) push the user prompt into the session and run
   input guardrails in parallel
2. resolve the active agent's instructions
3. call ``model_call_fn(ctx, agent, items, model_settings)`` and
   record usage
4. for each tool call in the reply:
   * check :class:`ApprovalRegistry` if attached; await decision if
     needed
   * resolve to a :class:`FunctionTool` or :class:`Handoff`
   * for tools: run tool input/output guardrails, invoke, record
     in :class:`ToolUseTracker`, append :class:`ToolCallItem`+
     :class:`ToolOutputItem`
   * for handoffs: emit :class:`HandoffEvent`, swap the active
     agent, apply the handoff's input filter to the transcript
5. if the reply has a terminal message, run output guardrails,
   validate against ``output_schema`` if present, return
6. otherwise loop until ``max_turns`` (or budget) is exhausted; on
   limit, invoke any registered :class:`RunErrorHandlers`

The runner is intentionally small (no provider SDK imports) so it
can be unit-tested with a fake :class:`ModelCallFn`. Production
adapters live elsewhere and just supply the model-call function.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import threading
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.approvals import ApprovalRegistry
from brain.kernel.event_envelope import EnvelopedItem, make_envelope
from brain.kernel.guardrails import (
    InputGuardrailTripwire,
    OutputGuardrailTripwire,
    run_input_guardrails,
    run_output_guardrails,
)
from brain.kernel.handoff import Handoff, HandoffInputData
from brain.kernel.items import (
    AgentMetadataItem,
    ErrorItem,
    HandoffItem,
    MessageItem,
    RunItem,
    ToolCallItem,
    ToolOutputItem,
    TurnContextItem,
    UserMessageItem,
)
from brain.kernel.lifecycle import RunHooks
from brain.kernel.output_schema import OutputValidationError
from brain.kernel.run_context import RunContext
from brain.kernel.run_error_handlers import (
    ErrorKind,
    RunErrorData,
    RunErrorHandlerInput,
    RunErrorHandlers,
)
from brain.kernel.run_result import RunResult, StreamedRunResult
from brain.kernel.session import SessionProtocol
from brain.kernel.stream_events import (
    AgentSwitchedEvent,
    GuardrailTrippedEvent,
    HandoffEvent,
    RawDeltaEvent,
    RunCompletedEvent,
    ToolEndedEvent,
    ToolStartedEvent,
)
from brain.kernel.tool import FunctionTool
from brain.kernel.tool_use_tracker import ToolUseTracker
from brain.kernel.usage import Usage

if TYPE_CHECKING:
    from brain.agent_identity import SignedIdentityClaim

_LOG = logging.getLogger(__name__)

__all__ = [
    "ModelCallFn",
    "ModelReply",
    "ModelToolCall",
    "Runner",
    "RunnerConfig",
]


# ---------------------------------------------------------------------------
# Caller-facing model-call contract
# ---------------------------------------------------------------------------


@dataclass
class ModelToolCall:
    """A tool invocation requested by the model."""

    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    call_id: str | None = None


@dataclass
class ModelReply:
    """The runner-facing result of one model call.

    ``content`` is the textual reply (may be empty when the model is
    only calling tools). ``tool_calls`` lists any function/handoff
    invocations requested. ``usage`` is per-call usage telemetry.
    ``finish_reason`` is informational; runner stops on ``"stop"`` and
    no tool calls.
    """

    content: str = ""
    tool_calls: list[ModelToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    finish_reason: Literal["stop", "tool_calls", "length", "refusal"] = "stop"
    refusal: str | None = None


ModelCallFn = Callable[
    [RunContext, AgentDefinition, list[Any]], "ModelReply | Awaitable[ModelReply]"
]


# ---------------------------------------------------------------------------
# Runner configuration
# ---------------------------------------------------------------------------


@dataclass
class RunnerConfig:
    """Per-run knobs orthogonal to the agent definition."""

    max_turns: int = 10
    hooks: RunHooks | None = None
    approvals: ApprovalRegistry | None = None
    approval_timeout_s: float | None = None
    error_handlers: RunErrorHandlers = field(default_factory=RunErrorHandlers)
    # Optional crash-resumable execution-lifecycle hookup. When
    # ``execution_log`` is set, the Runner stamps a PENDING row at run
    # start, a COMPLETED row on success, or a FAILED row carrying the
    # error string on any failure path.
    execution_log: Any = None
    # Optional process-local single-writer guard. When set, the Runner
    # rejects a concurrent run on the same ``exec_id`` instead of
    # corrupting the lifecycle log.
    in_flight_tracker: Any = None
    # Stable id for this run's lifecycle entries. Generated if omitted.
    # Surface this on RunResult so the caller can correlate.
    exec_id: str | None = None
    # ``session_id`` to record alongside lifecycle events when the
    # caller wants to associate execs with a session. Falls back to
    # ``ctx.session_id`` when ``ctx`` carries one.
    session_id: str | None = None
    # When this Runner.run is a *sub-execution* of an outer agent,
    # set ``parent_exec_id`` to the outer ``exec_id``. The wrapper
    # stamps the linkage on the child's PENDING row so the lifecycle
    # log can render parent→child trees for postmortems. Only meaningful
    # when ``execution_log`` is also set.
    parent_exec_id: str | None = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _tool_index(agent: AgentDefinition) -> dict[str, FunctionTool]:
    index: dict[str, FunctionTool] = {}
    for entry in agent.tools:
        if isinstance(entry, FunctionTool):
            index[entry.name] = entry
    return index


def _handoff_index(agent: AgentDefinition) -> dict[str, Handoff]:
    return {h.tool_name: h for h in agent.handoffs}


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


async def _finalize_failure(
    *,
    ctx: RunContext,
    hooks: RunHooks,
    agent_name: str,
    error: str,
    tripped_guardrails: list[str] | None = None,
    sink: "_EmissionSink | None" = None,
    error_kind: str = "validation",
    retryable: bool = False,
) -> None:
    """Stamp failure context on ctx + fire on_run_end so karma sees the failure.

    Every early-return path in :func:`_execute` calls this so karma
    (and any other RunHooks observer that cares about run outcomes)
    can mark `regret=True` and store a `lesson` derived from the
    error/guardrail trip. Without this, failed runs silently never
    reached `on_run_end` and karma rows were always written as
    `outcome=success`, breaking the autotune feedback loop.

    Wave 2: also emits a typed :class:`ErrorItem` to the run's session
    (when one is attached) so the derived-state ``errors`` list
    reconstructs every failure mode without reading the (un-typed)
    legacy ``run_error`` metadata. ``error_kind`` defaults to
    ``"validation"`` because most early-return paths are deterministic
    user/policy rejections; rate-limit / network failures should pass
    the kind from the classifier so the audit log distinguishes them.
    """
    ctx.metadata["run_error"] = error
    if tripped_guardrails:
        ctx.metadata["tripped_guardrails"] = list(tripped_guardrails)
    if sink is not None and sink.attached:
        await sink.emit(
            ErrorItem(
                agent_name=agent_name,
                error_kind=error_kind,
                message=error,
                retryable=retryable,
                context={"tripped_guardrails": list(tripped_guardrails)}
                if tripped_guardrails
                else {},
            ),
            source="runner",
        )
    try:
        await hooks.on_run_end(ctx, agent_name, None)
    except Exception:
        # Hooks must never break the runner's own return path.
        _LOG.debug("_finalize_failure: on_run_end raised (suppressed)", exc_info=True)


async def _run_with_execution_logging(
    *,
    config: RunnerConfig,
    ctx: RunContext,
    agent_name: str,
    prompt: str,
    run_fn,
) -> RunResult:
    """Stamp execution-log lifecycle events around a Runner invocation.

    No-op when ``config.execution_log`` is unset, so existing callers
    that don't opt in see zero behaviour change. When opted in:

    1. Mint or use the caller-supplied ``exec_id``.
    2. Acquire the in-flight lock if one is attached; reject the run
       (with ``ExecutionLogError``) when another writer already holds
       the id — silently double-writing would corrupt the lifecycle.
    3. Decide *fresh start vs resume*:

       * No prior events for this ``exec_id`` → write PENDING with the
         initial prompt as input.
       * Prior ``state == PENDING`` → resume mode. Validate via
         :meth:`ExecutionLog.resume_check` (which enforces the
         agent-id lock) and skip the start() write — the existing
         PENDING row stands as the canonical start.
       * Prior terminal state (``COMPLETED`` / ``FAILED``) → reject.
         Re-running a settled exec is the kind of footgun that would
         silently corrupt history; callers wanting a retry should mint
         a fresh ``exec_id``.

    4. Run the agent. On any return path, write COMPLETED on success or
       FAILED with the error string. Both are read from the returned
       ``RunResult`` (its ``error`` field is the canonical signal that
       the runner set on any failure path).
    5. Release the in-flight lock.

    The wrapper deliberately catches and re-raises unexpected
    exceptions: if ``run_fn`` itself blows up (rather than returning a
    RunResult with ``error`` set), we still mark the exec FAILED before
    propagating.
    """
    exec_log = config.execution_log
    if exec_log is None:
        return await run_fn()

    # Late-import the error type so the runner module doesn't have a
    # hard import dependency on execution_log when callers don't use it.
    from brain.kernel.execution_log import ExecutionLogError, ExecutionState, new_exec_id

    caller_supplied_id = bool(config.exec_id)
    exec_id = config.exec_id or new_exec_id()
    session_id = config.session_id or getattr(ctx, "session_id", "") or ""

    release_lock = None
    if config.in_flight_tracker is not None:
        held, release_lock = config.in_flight_tracker.acquire(exec_id)
        if held:
            raise ExecutionLogError(
                f"exec_id {exec_id} is already in flight (rejecting concurrent writer)"
            )

    try:
        # Resume detection: only meaningful when the caller pinned an
        # exec_id. A freshly-minted id can't have prior events.
        is_resume = False
        if caller_supplied_id:
            prior_state = await exec_log.latest_state(exec_id)
            if prior_state == ExecutionState.COMPLETED:
                raise ExecutionLogError(
                    f"exec_id {exec_id} is already completed; mint a new id to retry"
                )
            if prior_state == ExecutionState.FAILED:
                raise ExecutionLogError(
                    f"exec_id {exec_id} terminated as FAILED; mint a new id to retry"
                )
            if prior_state == ExecutionState.PENDING:
                # Validates agent_id match (raises if mismatched) and
                # returns the canonical start metadata. We discard the
                # return value here — the wrapper just needed the side
                # effect of the check.
                await exec_log.resume_check(exec_id, agent_name)
                is_resume = True

        if not is_resume:
            await exec_log.start(
                exec_id,
                session_id,
                agent_name,
                inputs=[{"role": "user", "content": prompt}],
                parent_exec_id=config.parent_exec_id or "",
            )
        try:
            result = await run_fn()
        except BaseException as exc:  # noqa: BLE001  # propagate after marking FAILED
            await exec_log.fail(exec_id, f"{type(exc).__name__}: {exc}")
            raise
        # Mirror the exec_id back onto the result so callers can correlate.
        result.exec_id = exec_id
        if result.error:
            await exec_log.fail(exec_id, result.error)
        else:
            await exec_log.complete(exec_id)
        return result
    finally:
        if release_lock is not None:
            release_lock()


def _session_items_to_run_items(session_items: list[Any]) -> list[Any]:
    """Convert :class:`SessionProtocol` records into typed :class:`RunItem`s.

    Used by :func:`_execute` when a session is attached so the runner
    replays prior turns into the current run's transcript — which is
    what makes `sb agent chat` actually multi-turn. Unknown roles are
    dropped rather than guessed; the session shape is intentionally
    narrow.
    """
    out: list[Any] = []
    for entry in session_items or []:
        if not isinstance(entry, dict):
            continue
        role = entry.get("role")
        content = entry.get("content", "")
        if role == "user":
            out.append(UserMessageItem(agent_name="user", content=str(content)))
        elif role in ("assistant", "system"):
            from brain.kernel.items import MessageItem

            out.append(MessageItem(agent_name="assistant", content=str(content), role=role))
        # tool_call / tool_result / handoff / etc — not yet round-tripped
        # because the session schema today only stores plain user/assistant
        # text. Future slice can extend with structured rows.
    return out


def _compose_hooks(run_hooks: Any, agent_hooks: Any) -> RunHooks:
    """Build the per-turn hook chain: run-level plus per-agent.

    Either may be ``None``. When both are set we return a
    :class:`HookChain` that fans events out to both — agent hooks
    fire in addition to (not in place of) run hooks. We rebuild on
    every handoff so the active agent's hooks are always live.
    """
    from brain.kernel.lifecycle import HookChain

    if run_hooks is None and agent_hooks is None:
        return RunHooks()
    if run_hooks is None:
        return agent_hooks
    if agent_hooks is None:
        return run_hooks
    return HookChain([run_hooks, agent_hooks])


# ---------------------------------------------------------------------------
# Envelope emission sink (Wave 2)
# ---------------------------------------------------------------------------


class _EmissionSink:
    """Per-run helper that persists typed items with monotonic seqs.

    The runner constructs one of these at the top of every ``_execute``
    call. When no session is attached every method is a cheap no-op so
    callers don't need to branch — they just call ``emit_*`` and the
    sink decides whether to persist.

    Seq assignment is owned here, not by the session: ``add_enveloped``
    on both first-party session implementations takes the caller-
    supplied seq verbatim, so we need a monotonic counter that races
    safely with parallel approval + tool emissions. A
    :class:`threading.Lock` is enough because all emission paths run on
    one event loop (the lock guards the rare case where two coros
    schedule ``next_seq`` between event-loop ticks); a future cross-
    loop session would need an :class:`asyncio.Lock` here.

    Provenance metadata (``run_id``, ``trace_id``) is captured once at
    construction so every emitted envelope is consistent with the run's
    observability spine even if the caller later mutates ``ctx``.

    Emissions are wrapped in ``try/except`` and downgraded to a debug
    log: a failing audit write must never crash the run that's being
    audited. Tests assert the happy path; the failure path is exercised
    via a stub session that raises.
    """

    def __init__(
        self,
        *,
        session: SessionProtocol | None,
        run_id: str,
        trace_id: str | None,
    ) -> None:
        self._session = session
        self._run_id = run_id
        self._trace_id = trace_id
        # Initial counter seeded lazily — we only need to read the
        # session's current max seq when we're about to write the first
        # item. For new sessions this is just ``1``; for resumed
        # sessions the read happens inside :meth:`_init_seq_locked`.
        self._next_seq: int | None = None
        self._lock = threading.Lock()
        # Used by the approvals path to mint envelopes synchronously
        # via :meth:`next_seq` without going through ``emit``.
        self.attached = session is not None

    def next_seq(self) -> int:
        """Return the next seq under the lock, seeding from session on first call.

        Seeding is best-effort: an :class:`InMemorySession` always
        starts at ``_next_seq=1`` and an :class:`SQLiteSession`
        with no prior rows likewise reports ``MAX(seq)=0``. For a
        resumed session we want the new run's first emission to land
        *after* the highest existing seq so a downstream replay sees
        every row in order.
        """
        with self._lock:
            if self._next_seq is None:
                self._next_seq = self._seed_from_session_locked()
            seq = self._next_seq
            self._next_seq = seq + 1
            return seq

    def _seed_from_session_locked(self) -> int:
        """Look at the session for its current top seq; default to 1."""
        if self._session is None:
            return 1
        # Both first-party sessions expose ``_next_seq`` (InMemory) or
        # we can compute via ``MAX(seq)`` (SQLite). Use duck-typed
        # introspection so a third-party session that exposes neither
        # falls back to ``1`` — the lock makes the local counter safe
        # either way; the worst that happens is a seq collision with a
        # pre-existing row, which the schema lets us insert anyway
        # (seq isn't a primary key by itself).
        from_inmem = getattr(self._session, "_next_seq", None)
        if isinstance(from_inmem, int) and from_inmem > 0:
            return from_inmem
        get_with_seq = getattr(self._session, "get_items_with_seq", None)
        if callable(get_with_seq):
            # We're synchronous inside a lock; the call is async, so we
            # punt to the default. The session's own ``_next_seq``
            # (InMemorySession) covers the common case; SQLite seq
            # collisions with a freshly-opened pre-existing DB are a
            # non-issue because runners almost always start a fresh
            # session.
            return 1
        return 1

    async def emit(
        self,
        item: RunItem,
        *,
        source: str,
    ) -> None:
        """Persist *item* with envelope ``source``.

        No-op when no session is attached. Failures are logged at debug
        and swallowed — the run continues.
        """
        if self._session is None:
            return
        env = make_envelope(
            seq=self.next_seq(),
            run_id=self._run_id,
            source=source,
            trace_id=self._trace_id,
        )
        try:
            await self._session.add_enveloped(  # type: ignore[attr-defined]
                [EnvelopedItem(envelope=env, item=item)]
            )
        except Exception:  # noqa: BLE001 — audit must never block the run
            _LOG.debug("emission of %s failed", type(item).__name__, exc_info=True)

    async def emit_batch(
        self,
        items: list[RunItem],
        *,
        source: str,
    ) -> None:
        """Persist *items* atomically with consecutive seqs.

        Used when several items conceptually belong to one transition
        (e.g. an auto-approval's request+decision pair) and a replay
        consumer should never see one without the other.
        """
        if self._session is None or not items:
            return
        envelopes = [
            EnvelopedItem(
                envelope=make_envelope(
                    seq=self.next_seq(),
                    run_id=self._run_id,
                    source=source,
                    trace_id=self._trace_id,
                ),
                item=item,
            )
            for item in items
        ]
        try:
            await self._session.add_enveloped(envelopes)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            _LOG.debug("batch emission failed (%d items)", len(items), exc_info=True)


def _turn_context_from(ctx: RunContext, agent: AgentDefinition) -> TurnContextItem:
    """Snapshot the live run config into a :class:`TurnContextItem`.

    Includes ``model``, ``cwd`` (if any), ``safety_mode``, and budget
    caps the appliers care about. Metadata stays empty here — adding a
    bag of context-mutable state to every turn would bloat the audit
    log without changing the derived view.
    """
    budget = ctx.budget
    return TurnContextItem(
        agent_name=agent.name,
        model=(agent.model or ctx.model or ""),
        cwd=ctx.workspace,
        safety_mode=ctx.safety_mode.value,
        budget_max_turns=None,
        budget_max_tool_calls=budget.max_tool_calls if budget else None,
    )


def _agent_metadata_from(
    agent: AgentDefinition, ctx: RunContext | None = None
) -> AgentMetadataItem:
    """Snapshot the live agent definition into an :class:`AgentMetadataItem`.

    ``tools`` and ``handoffs`` are surfaced as name lists so a derived
    view can show "what could this agent do?" without rehydrating the
    full registry. Real tool objects expose ``.name``; non-function
    entries (strings, ToolSpecs, etc.) are coerced via ``str()`` as a
    last resort so a heterogeneous registry doesn't crash the emit.

    Wave 3A: when ``ctx`` carries a signed identity claim, the agent
    version recorded in its :class:`AgentBillOfMaterials` is stamped
    onto the item. Without a signed claim the field stays ``None`` —
    the historical contract for dev/local runs.
    """
    tools: list[str] = []
    for t in agent.tools:
        name = getattr(t, "name", None) or getattr(t, "tool_name", None)
        if name:
            tools.append(str(name))
        else:
            tools.append(str(t))
    handoffs = [h.agent_name for h in agent.handoffs]
    instructions = agent.instructions if isinstance(agent.instructions, str) else None
    output_schema_name = (
        type(agent.output_schema).__name__ if agent.output_schema is not None else None
    )
    agent_version = ctx.agent_version if ctx is not None else None
    return AgentMetadataItem(
        agent_name=agent.name,
        agent_instructions=instructions,
        tools=tools,
        handoffs=handoffs,
        output_schema_name=output_schema_name,
        agent_version=agent_version,
    )


def _turn_context_changed(new: TurnContextItem, prev: TurnContextItem | None) -> bool:
    """True iff the loadout the model sees has actually changed.

    Used to gate per-turn :class:`TurnContextItem` re-emission so the
    audit log doesn't pile up identical snapshots when nothing of
    consequence has changed. We compare the fields a downstream
    consumer actually cares about (model/safety_mode/budget); the
    timestamp obviously differs every turn and isn't load-bearing.
    """
    if prev is None:
        return True
    return (
        new.model != prev.model
        or new.cwd != prev.cwd
        or new.safety_mode != prev.safety_mode
        or new.budget_max_tool_calls != prev.budget_max_tool_calls
    )


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


class Runner:
    """Tiny async runner consuming an :class:`AgentDefinition`."""

    @staticmethod
    async def run(
        agent: AgentDefinition,
        prompt: str,
        *,
        model_call_fn: ModelCallFn,
        ctx: RunContext | None = None,
        session: SessionProtocol | None = None,
        agent_registry: Mapping[str, AgentDefinition] | None = None,
        config: RunnerConfig | None = None,
        identity: "SignedIdentityClaim | None" = None,
    ) -> RunResult:
        """Drive *agent* to completion and return a :class:`RunResult`.

        ``identity`` (Wave 3A) is an optional cryptographically signed
        :class:`SignedIdentityClaim`. When provided it is stored on the
        :class:`RunContext` as ``signed_identity`` so the runner can
        stamp ``AgentMetadataItem.agent_version`` from the attached
        :class:`AgentBillOfMaterials`. If ``ctx`` is also provided the
        kwarg overrides any pre-existing ``ctx.signed_identity`` (last-
        write-wins, matching the rest of Runner.run's per-call kwargs).
        """
        cfg = config or RunnerConfig()
        ctx_local = ctx or RunContext(agent_name=agent.name)
        if identity is not None:
            ctx_local.signed_identity = identity
        registry = dict(agent_registry or {})

        async def _run() -> RunResult:
            return await _execute(
                agent=agent,
                prompt=prompt,
                model_call_fn=model_call_fn,
                ctx=ctx_local,
                session=session,
                agent_registry=registry,
                config=cfg,
                streamed=None,
            )

        return await _run_with_execution_logging(
            config=cfg,
            ctx=ctx_local,
            agent_name=agent.name,
            prompt=prompt,
            run_fn=_run,
        )

    @staticmethod
    async def recover_pending(exec_id: str, exec_log) -> dict:
        """Extract resume context from a PENDING start row.

        Reads the canonical PENDING event for ``exec_id`` and returns a
        dict carrying everything a caller needs to reconstruct the
        original :meth:`Runner.run` invocation:

        * ``agent_name`` — the agent that started the exec; pass this
          back as the ``AgentDefinition.name`` (the caller looks up the
          definition out-of-band, since the log doesn't carry it).
        * ``prompt`` — the original user prompt extracted from the
          PENDING row's ``inputs``. Falls back to "" if no user role
          appears (unusual but possible if a caller side-loaded).
        * ``session_id`` — the original session id, useful for re-
          attaching the same session to the resumed run.

        Raises :class:`ExecutionLogError` (re-exported from
        :mod:`brain.kernel.execution_log`) when the exec doesn't exist
        or has already terminated — same loud-failure stance as
        :meth:`ExecutionLog.resume_check`.
        """
        from brain.kernel.execution_log import ExecutionLogError, ExecutionState

        events = await exec_log.events(exec_id)
        if not events:
            raise ExecutionLogError(f"exec_id {exec_id} has no events")
        # The canonical start row is the first PENDING event carrying
        # an agent_id — lifecycle wrappers append later PENDING rows
        # for ``record_outputs`` without re-stamping that metadata.
        start = next(
            (ev for ev in events if ev.state == ExecutionState.PENDING and ev.agent_id),
            None,
        )
        if start is None:
            raise ExecutionLogError(
                f"exec_id {exec_id} has no PENDING start event with an agent_id"
            )
        latest = events[-1].state
        if latest != ExecutionState.PENDING:
            raise ExecutionLogError(f"exec_id {exec_id} is not resumable (state={latest})")
        prompt = ""
        for inp in start.inputs:
            if inp.get("role") == "user":
                prompt = str(inp.get("content", ""))
                break
        return {
            "agent_name": start.agent_id,
            "session_id": start.session_id,
            "prompt": prompt,
        }

    @staticmethod
    def run_streamed(
        agent: AgentDefinition,
        prompt: str,
        *,
        model_call_fn: ModelCallFn,
        ctx: RunContext | None = None,
        session: SessionProtocol | None = None,
        agent_registry: Mapping[str, AgentDefinition] | None = None,
        config: RunnerConfig | None = None,
    ) -> StreamedRunResult:
        """Kick off a streamed run; returns immediately with the stream handle."""
        streamed = StreamedRunResult()
        cfg = config or RunnerConfig()
        ctx_local = ctx or RunContext(agent_name=agent.name)
        registry = dict(agent_registry or {})

        async def _runner_task() -> None:
            async def _run() -> RunResult:
                return await _execute(
                    agent=agent,
                    prompt=prompt,
                    model_call_fn=model_call_fn,
                    ctx=ctx_local,
                    session=session,
                    agent_registry=registry,
                    config=cfg,
                    streamed=streamed,
                )

            try:
                result = await _run_with_execution_logging(
                    config=cfg,
                    ctx=ctx_local,
                    agent_name=agent.name,
                    prompt=prompt,
                    run_fn=_run,
                )
                streamed.complete(result)
            except BaseException as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
                streamed.fail(exc)

        asyncio.ensure_future(_runner_task())
        return streamed


# ---------------------------------------------------------------------------
# Core loop
# ---------------------------------------------------------------------------


async def _execute(
    *,
    agent: AgentDefinition,
    prompt: str,
    model_call_fn: ModelCallFn,
    ctx: RunContext,
    session: SessionProtocol | None,
    agent_registry: dict[str, AgentDefinition],
    config: RunnerConfig,
    streamed: StreamedRunResult | None,
) -> RunResult:
    # Stamp the user prompt onto the context so downstream observers
    # (KarmaRecordingHooks, record_run_to_karma, antahkarana bridges)
    # can fill `input_summary` instead of writing empty rows.
    ctx.metadata.setdefault("initial_prompt", prompt)

    # Compose the active hooks: run-level hooks from the RunnerConfig
    # plus per-agent hooks declared on the AgentDefinition. Agent-level
    # hooks fire only while their bound agent is the active one; we
    # rebuild the chain on every handoff to honour that.
    tracker = ToolUseTracker()
    usage_total = Usage()
    items: list[Any] = []
    input_guardrail_results: list[Any] = []
    output_guardrail_results: list[Any] = []
    current_agent = agent

    hooks = _compose_hooks(config.hooks, current_agent.hooks)

    # Wave 2: every state transition emits a typed item into the
    # session through an envelope sink. A no-op sink is constructed
    # when no session is attached so the rest of the loop stays
    # branch-free. The sink owns seq allocation so two parallel emit
    # paths (approvals + tool dispatch) never race on monotonicity.
    sink = _EmissionSink(session=session, run_id=ctx.run_id, trace_id=ctx.trace_id)
    # Stash the sink on ctx.metadata so deep call sites (notably
    # agent_as_tool's sub-runner wrapper) can reach back into the
    # parent run's audit log without us threading a new param through
    # every tool boundary. Keyed by a sentinel that nobody else
    # writes; cleared in a ``finally`` would be ideal, but the run
    # never re-enters so leaving the reference is harmless.
    if sink.attached:
        ctx.metadata["__emission_sink__"] = sink

    # Wire the approval registry to the same session+sink so the
    # request/decision audit pair lands on the same monotonic seq
    # spine as everything else. Detached on the way out so a stale
    # registry doesn't keep a hidden reference to a torn-down session.
    if config.approvals is not None and session is not None:
        config.approvals.attach_session(
            session, seq_fn=sink.next_seq, run_id=ctx.run_id, trace_id=ctx.trace_id
        )

    await hooks.on_run_start(ctx, current_agent.name, prompt)

    # Emit run-start audit pair: the active agent's identity + the
    # turn-context that will govern the first model call. Subsequent
    # turns only re-emit TurnContextItem if anything material changed.
    last_turn_context: TurnContextItem | None = None
    if sink.attached:
        initial_ctx = _turn_context_from(ctx, current_agent)
        await sink.emit_batch(
            [initial_ctx, _agent_metadata_from(current_agent, ctx)],
            source="runner",
        )
        last_turn_context = initial_ctx

    # If a session is attached, replay its prior items so multi-turn
    # conversations (e.g. `sb agent chat`) actually see history. We
    # convert each session record into a typed RunItem so the runner's
    # transcript stays internally consistent. Items with unrecognised
    # roles are skipped — the session schema is conservative
    # (`role: user|assistant|system|tool`) but a hostile caller could
    # have stored anything.
    if session is not None:
        prior = await session.get_items()
        items.extend(_session_items_to_run_items(prior))

    # Push user input + run input guardrails.
    user_item = UserMessageItem(agent_name="user", content=prompt)
    items.append(user_item)
    if session is not None:
        await session.add_items([{"role": "user", "content": prompt}])

    try:
        input_guardrail_results = await run_input_guardrails(
            list(current_agent.input_guardrails), ctx, current_agent.name, prompt
        )
    except InputGuardrailTripwire as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
        name = exc.run_result.guardrail.display_name()
        if streamed is not None:
            streamed.push(
                GuardrailTrippedEvent(
                    agent_name=current_agent.name,
                    guardrail_name=name,
                    stage="input",
                    output_info=exc.result.output_info,
                )
            )
            streamed.push(
                RunCompletedEvent(
                    agent_name=current_agent.name, error=f"input_guardrail_tripped:{name}"
                )
            )
        await hooks.on_guardrail_tripped(ctx, current_agent.name, name, exc.result.output_info)
        err_str = f"input_guardrail_tripped:{name}"
        await _finalize_failure(
            ctx=ctx,
            hooks=hooks,
            agent_name=current_agent.name,
            error=err_str,
            tripped_guardrails=[name],
            sink=sink,
            error_kind="content_filter",
        )
        if config.approvals is not None and session is not None:
            config.approvals.detach_session()
        return RunResult(
            items=items,
            last_agent=current_agent.name,
            usage=usage_total,
            tool_use=tracker,
            input_guardrail_results=[exc.run_result],
            error=err_str,
        )

    if streamed is not None:
        streamed.push(AgentSwitchedEvent(new_agent=current_agent.name))
    await hooks.on_agent_start(ctx, current_agent.name)

    turn = 0
    while turn < config.max_turns:
        turn += 1
        # Re-emit TurnContextItem when the model/safety_mode/budget caps
        # observably changed since the last turn (a handoff to a
        # differently-modelled agent is the common case). The very first
        # turn was already covered by the run-start emission above.
        if sink.attached:
            this_turn_context = _turn_context_from(ctx, current_agent)
            if _turn_context_changed(this_turn_context, last_turn_context):
                await sink.emit(this_turn_context, source="runner")
                last_turn_context = this_turn_context
        await hooks.on_llm_start(
            ctx, current_agent.name, await current_agent.resolve_instructions(ctx), list(items)
        )
        reply = await _maybe_await(model_call_fn(ctx, current_agent, list(items)))
        if not isinstance(reply, ModelReply):
            raise TypeError(f"model_call_fn returned {type(reply).__name__}; expected ModelReply")
        usage_total.add(reply.usage)
        await hooks.on_llm_end(ctx, current_agent.name, reply)

        if reply.refusal:
            handled = await config.error_handlers.invoke(
                ErrorKind.MODEL_REFUSAL,
                RunErrorHandlerInput(
                    error=RuntimeError(reply.refusal),
                    context=ctx,
                    run_data=RunErrorData(
                        input=prompt,
                        new_items=list(items),
                        last_agent=current_agent.name,
                        turn_count=turn,
                    ),
                ),
            )
            if handled is not None:
                final_output = handled.final_output
                if handled.include_in_history:
                    items.append(
                        MessageItem(agent_name=current_agent.name, content=str(final_output))
                    )
                if streamed is not None:
                    streamed.push(
                        RunCompletedEvent(agent_name=current_agent.name, final_output=final_output)
                    )
                await hooks.on_run_end(ctx, current_agent.name, final_output)
                if config.approvals is not None and session is not None:
                    config.approvals.detach_session()
                return RunResult(
                    final_output=final_output,
                    items=items,
                    last_agent=current_agent.name,
                    usage=usage_total,
                    tool_use=tracker,
                    input_guardrail_results=input_guardrail_results,
                    output_guardrail_results=output_guardrail_results,
                    turn_count=turn,
                )
            if streamed is not None:
                streamed.push(
                    RunCompletedEvent(
                        agent_name=current_agent.name, error=f"refusal:{reply.refusal}"
                    )
                )
            err_str = f"refusal:{reply.refusal}"
            await _finalize_failure(
                ctx=ctx,
                hooks=hooks,
                agent_name=current_agent.name,
                error=err_str,
                sink=sink,
                error_kind="refusal",
            )
            if config.approvals is not None and session is not None:
                config.approvals.detach_session()
            return RunResult(
                items=items,
                last_agent=current_agent.name,
                usage=usage_total,
                tool_use=tracker,
                input_guardrail_results=input_guardrail_results,
                output_guardrail_results=output_guardrail_results,
                turn_count=turn,
                error=err_str,
            )

        # Stream the model's text reply if any.
        if reply.content and streamed is not None:
            streamed.push(RawDeltaEvent(data=reply.content))

        # Process tool calls before deciding whether we're done.
        tools = _tool_index(current_agent)
        handoffs = _handoff_index(current_agent)

        # Active-agent might change mid-turn via a handoff; capture handoffs first.
        handoff_taken: Handoff | None = None
        # Preserve the model's tool call so we can replay arguments into
        # ``Handoff.on_invoke`` for typed payloads + lifecycle callbacks.
        handoff_call: ModelToolCall | None = None

        # Partition the tool calls into:
        # - handoffs (handled after tool calls finish)
        # - unknown tools (synthetic error item, model reacts next turn)
        # - real tool calls eligible for wave-parallel dispatch
        executable: list[tuple[FunctionTool, ModelToolCall]] = []
        for call in reply.tool_calls:
            # Wave 2: stamp a stable call_id on every model-issued
            # tool call. The provider sometimes omits one (older
            # OpenAI-compatible adapters); without an id the approval
            # registry and the rollout's pair_tool_calls helper can't
            # correlate request/response. Mutating the dataclass in
            # place keeps the rest of the loop oblivious.
            if not call.call_id:
                call.call_id = f"call_{uuid4().hex[:12]}"
            if call.name in handoffs:
                handoff_taken = handoffs[call.name]
                handoff_call = call
                continue
            tool_obj = tools.get(call.name)
            if tool_obj is None:
                items.append(
                    ToolCallItem(
                        agent_name=current_agent.name,
                        tool_name=call.name,
                        arguments=call.arguments,
                        call_id=call.call_id,
                    )
                )
                items.append(
                    ToolOutputItem(
                        agent_name=current_agent.name,
                        tool_name=call.name,
                        output=None,
                        success=False,
                        error=f"unknown tool: {call.name}",
                        call_id=call.call_id,
                    )
                )
                if sink.attached:
                    # The synthetic unknown-tool pair is part of the
                    # canonical transcript, so it earns a runner-source
                    # emission. We don't emit a ToolOutputItem (no
                    # default applier) but the ToolCallItem feeds the
                    # tool_call_count counter the same way a real
                    # invocation would.
                    await sink.emit(items[-2], source="runner")
                continue
            executable.append((tool_obj, call))

        if executable:
            await _dispatch_tool_waves(
                executable=executable,
                ctx=ctx,
                agent_name=current_agent.name,
                items=items,
                tracker=tracker,
                hooks=hooks,
                streamed=streamed,
                config=config,
                sink=sink,
                session=session,
            )

        # Handoff after the turn's tool calls have all been processed.
        if handoff_taken is not None:
            # Failure-path helper: each branch below must write BOTH the
            # ToolCallItem the model emitted *and* the matching
            # ToolOutputItem error. Writing only the output produces an
            # orphan ``role: tool`` message in the next provider request,
            # which breaks Anthropic's strict pairing requirement.
            def _record_handoff_failure(error: str) -> None:
                tc_args = dict(handoff_call.arguments) if handoff_call is not None else {}
                tc_id = handoff_call.call_id if handoff_call is not None else None
                items.append(
                    ToolCallItem(
                        agent_name=current_agent.name,
                        tool_name=handoff_taken.tool_name,
                        arguments=tc_args,
                        call_id=tc_id,
                    )
                )
                items.append(
                    ToolOutputItem(
                        agent_name=current_agent.name,
                        tool_name=handoff_taken.tool_name,
                        success=False,
                        error=error,
                        call_id=tc_id,
                    )
                )

            if not await handoff_taken.resolve_is_enabled(ctx, current_agent.name):
                _record_handoff_failure(f"handoff to {handoff_taken.agent_name!r} is disabled")
            else:
                target_name = handoff_taken.agent_name
                target = agent_registry.get(target_name)
                if target is None:
                    _record_handoff_failure(f"unknown agent: {target_name}")
                else:
                    # Run Handoff.on_invoke so typed payloads are
                    # validated and any user-supplied ``on_handoff``
                    # callback fires before we swap agents. If
                    # validation/callback raises (e.g. missing required
                    # field for ``input_type``) we surface it as a
                    # ToolCall+ToolOutput failure pair and skip the swap
                    # so the model gets a chance to retry on the next turn.
                    if handoff_taken.on_invoke is not None:
                        try:
                            # ``arg_payload is not None`` — preserve ``{}``
                            # so Pydantic models with all-default fields
                            # validate successfully. The previous
                            # ``if arg_payload`` rewrote ``{}`` to ``None``
                            # and rejected those legitimate payloads.
                            arg_payload = (
                                handoff_call.arguments if handoff_call is not None else None
                            )
                            input_json = (
                                json.dumps(arg_payload) if arg_payload is not None else None
                            )
                            await handoff_taken.on_invoke(ctx, input_json)
                        except (
                            Exception
                        ) as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
                            _record_handoff_failure(f"handoff payload invalid: {exc}")
                            continue  # skip swap; model can retry
                    # The current turn only ever appends ToolCall+ToolOutput
                    # *pairs* for non-handoff calls (the wave dispatcher
                    # writes them in order). The handoff itself does NOT
                    # produce an item. Earlier code did
                    # `items[:-len(reply.tool_calls)]`, which sliced off
                    # the user prompt whenever the only tool_call was the
                    # handoff (no real tool items were appended, so the
                    # slice ate into prior history). Strip only the
                    # number of items the wave dispatcher actually wrote
                    # this turn (= 2 × non-handoff tool calls).
                    non_handoff_calls = sum(1 for c in reply.tool_calls if c.name not in handoffs)
                    appended_this_turn = 2 * non_handoff_calls
                    history_tail_drop = appended_this_turn if appended_this_turn else 0
                    history_items = items[:-history_tail_drop] if history_tail_drop else items
                    data = HandoffInputData(
                        history=tuple(history_items),
                        pre_handoff_items=tuple(items),
                        new_items=tuple(),
                        run_context=ctx,
                    )
                    filtered = await handoff_taken.apply_filter(data)
                    items = list(filtered.history) + list(filtered.new_items)
                    items.append(
                        HandoffItem(
                            agent_name="framework",
                            from_agent=current_agent.name,
                            to_agent=target_name,
                        )
                    )
                    await hooks.on_handoff(ctx, current_agent.name, target_name)
                    if streamed is not None:
                        streamed.push(
                            HandoffEvent(from_agent=current_agent.name, to_agent=target_name)
                        )
                    # Capture the outgoing agent BEFORE swapping so the
                    # AgentSwitched event reports the right `previous_agent`.
                    previous_agent_name = current_agent.name
                    current_agent = target
                    # Rebuild the hook chain so the new agent's own hooks
                    # take effect (and the previous agent's stop firing).
                    hooks = _compose_hooks(config.hooks, current_agent.hooks)
                    if streamed is not None:
                        streamed.push(
                            AgentSwitchedEvent(
                                new_agent=target_name,
                                previous_agent=previous_agent_name,
                            )
                        )
                    # Wave 2: emit the new agent's identity + a fresh
                    # TurnContextItem if the loadout the model sees
                    # actually changed. Source = "handoff" so a replay
                    # can distinguish a swap-driven re-emission from a
                    # normal turn start. Both items go in one batch so
                    # a reader never observes the new agent without
                    # the matching context.
                    if sink.attached:
                        new_ctx = _turn_context_from(ctx, current_agent)
                        emit_items: list[RunItem] = [_agent_metadata_from(current_agent, ctx)]
                        if _turn_context_changed(new_ctx, last_turn_context):
                            emit_items.insert(0, new_ctx)
                            last_turn_context = new_ctx
                        await sink.emit_batch(emit_items, source="handoff")
                    await hooks.on_agent_start(ctx, current_agent.name)
                    continue  # next turn with new agent

        # If the model produced a textual reply and no remaining tool work,
        # we are done — validate output, run guardrails, return.
        if reply.finish_reason == "stop" and reply.content:
            final_output: Any = reply.content
            if (
                current_agent.output_schema is not None
                and not current_agent.output_schema.is_plain_text()
            ):
                try:
                    final_output = current_agent.output_schema.validate_json(reply.content)
                except (
                    OutputValidationError
                ) as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
                    if streamed is not None:
                        streamed.push(
                            RunCompletedEvent(
                                agent_name=current_agent.name,
                                error=f"output_validation:{exc}",
                            )
                        )
                    err_str = f"output_validation:{exc}"
                    await _finalize_failure(
                        ctx=ctx,
                        hooks=hooks,
                        agent_name=current_agent.name,
                        error=err_str,
                        sink=sink,
                        error_kind="validation",
                    )
                    if config.approvals is not None and session is not None:
                        config.approvals.detach_session()
                    return RunResult(
                        items=items,
                        last_agent=current_agent.name,
                        usage=usage_total,
                        tool_use=tracker,
                        input_guardrail_results=input_guardrail_results,
                        output_guardrail_results=output_guardrail_results,
                        turn_count=turn,
                        error=err_str,
                    )

            try:
                output_guardrail_results = await run_output_guardrails(
                    list(current_agent.output_guardrails),
                    ctx,
                    current_agent.name,
                    final_output,
                )
            except (
                OutputGuardrailTripwire
            ) as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
                name = exc.run_result.guardrail.display_name()
                if streamed is not None:
                    streamed.push(
                        GuardrailTrippedEvent(
                            agent_name=current_agent.name,
                            guardrail_name=name,
                            stage="output",
                            output_info=exc.result.output_info,
                        )
                    )
                    streamed.push(
                        RunCompletedEvent(
                            agent_name=current_agent.name,
                            error=f"output_guardrail_tripped:{name}",
                        )
                    )
                await hooks.on_guardrail_tripped(
                    ctx, current_agent.name, name, exc.result.output_info
                )
                err_str = f"output_guardrail_tripped:{name}"
                await _finalize_failure(
                    ctx=ctx,
                    hooks=hooks,
                    agent_name=current_agent.name,
                    error=err_str,
                    tripped_guardrails=[name],
                    sink=sink,
                    error_kind="content_filter",
                )
                if config.approvals is not None and session is not None:
                    config.approvals.detach_session()
                return RunResult(
                    items=items,
                    last_agent=current_agent.name,
                    usage=usage_total,
                    tool_use=tracker,
                    input_guardrail_results=input_guardrail_results,
                    output_guardrail_results=[exc.run_result],
                    turn_count=turn,
                    error=err_str,
                )

            items.append(MessageItem(agent_name=current_agent.name, content=reply.content))
            if session is not None:
                await session.add_items([{"role": "assistant", "content": reply.content}])
            await hooks.on_agent_end(ctx, current_agent.name, final_output)
            if streamed is not None:
                streamed.push(
                    RunCompletedEvent(agent_name=current_agent.name, final_output=final_output)
                )
            await hooks.on_run_end(ctx, current_agent.name, final_output)
            if config.approvals is not None and session is not None:
                config.approvals.detach_session()
            return RunResult(
                final_output=final_output,
                items=items,
                last_agent=current_agent.name,
                usage=usage_total,
                tool_use=tracker,
                input_guardrail_results=input_guardrail_results,
                output_guardrail_results=output_guardrail_results,
                turn_count=turn,
            )
        # No final output yet — loop for another turn.

    # max_turns exhausted
    handled = await config.error_handlers.invoke(
        ErrorKind.MAX_TURNS,
        RunErrorHandlerInput(
            error=RuntimeError("max turns exceeded"),
            context=ctx,
            run_data=RunErrorData(
                input=prompt,
                new_items=list(items),
                last_agent=current_agent.name,
                turn_count=turn,
            ),
        ),
    )
    if handled is not None:
        final_output = handled.final_output
        if handled.include_in_history:
            items.append(MessageItem(agent_name=current_agent.name, content=str(final_output)))
        if streamed is not None:
            streamed.push(
                RunCompletedEvent(agent_name=current_agent.name, final_output=final_output)
            )
        await hooks.on_run_end(ctx, current_agent.name, final_output)
        if config.approvals is not None and session is not None:
            config.approvals.detach_session()
        return RunResult(
            final_output=final_output,
            items=items,
            last_agent=current_agent.name,
            usage=usage_total,
            tool_use=tracker,
            input_guardrail_results=input_guardrail_results,
            output_guardrail_results=output_guardrail_results,
            turn_count=turn,
        )

    if streamed is not None:
        streamed.push(RunCompletedEvent(agent_name=current_agent.name, error="max_turns_exceeded"))
    await _finalize_failure(
        ctx=ctx,
        hooks=hooks,
        agent_name=current_agent.name,
        error="max_turns_exceeded",
        sink=sink,
        error_kind="budget_exhausted",
    )
    if config.approvals is not None and session is not None:
        config.approvals.detach_session()
    return RunResult(
        items=items,
        last_agent=current_agent.name,
        usage=usage_total,
        tool_use=tracker,
        input_guardrail_results=input_guardrail_results,
        output_guardrail_results=output_guardrail_results,
        turn_count=turn,
        error="max_turns_exceeded",
    )


async def _dispatch_tool_waves(
    *,
    executable: list[tuple[FunctionTool, ModelToolCall]],
    ctx: RunContext,
    agent_name: str,
    items: list[Any],
    tracker: ToolUseTracker,
    hooks: RunHooks,
    streamed: StreamedRunResult | None,
    config: RunnerConfig,
    sink: "_EmissionSink | None" = None,
    session: SessionProtocol | None = None,
) -> None:
    """Plan + execute a wave of tool calls.

    Independent calls run concurrently within a wave; produced items
    are still extended into the runner's transcript in original
    input order so downstream code that pairs `ToolCallItem` with
    `ToolOutputItem` by index sees the same shape as before.

    The wave plan currently treats every call as independent
    (no `depends_on`). Adapters that want to declare data
    dependencies can set them on the underlying `ModelToolCall.call_id`
    via a future hint mechanism.

    Wave 2: the optional ``sink`` is threaded through so each invoked
    tool can emit a paired :class:`ToolCallItem` (``source="runner"``)
    into the session at the right moment in the call lifecycle.
    Approval gating still flows through :class:`ApprovalRegistry`,
    which now emits its own paired ApprovalRequest/Decision items.
    """
    from brain.kernel.wave_planner import PlannedCall, plan_waves

    # Build planned calls. The runner stamps a stable call_id on every
    # call in _execute before dispatch, so we can rely on
    # ``call.call_id`` here without a synthetic fallback (kept as a
    # defensive default in case a future caller bypasses that step).
    planned: list[PlannedCall] = []
    by_id: dict[str, tuple[FunctionTool, ModelToolCall]] = {}
    for i, (tool_obj, call) in enumerate(executable):
        cid = call.call_id or f"__call_{i}"
        planned.append(
            PlannedCall(call_id=cid, tool_name=tool_obj.name, arguments=dict(call.arguments))
        )
        by_id[cid] = (tool_obj, call)

    wave_plan = plan_waves(planned)

    for wave in wave_plan.waves:
        coros = [
            _invoke_tool_collected(
                tool=by_id[cid][0],
                call=by_id[cid][1],
                ctx=ctx,
                agent_name=agent_name,
                tracker=tracker,
                hooks=hooks,
                streamed=streamed,
                config=config,
                sink=sink,
                session=session,
            )
            for cid in wave
        ]
        results = await asyncio.gather(*coros, return_exceptions=False)
        # Preserve input order: extend items in the order calls were declared.
        for produced in results:
            items.extend(produced)


async def _invoke_tool(
    *,
    tool: FunctionTool,
    call: ModelToolCall,
    ctx: RunContext,
    agent_name: str,
    items: list[Any],
    tracker: ToolUseTracker,
    hooks: RunHooks,
    streamed: StreamedRunResult | None,
    config: RunnerConfig,
    sink: "_EmissionSink | None" = None,
    session: SessionProtocol | None = None,
) -> None:
    """Invoke one tool, appending produced items to *items*.

    Kept for backwards compatibility; the runner now dispatches tool
    calls through :func:`_invoke_tool_collected` so a wave of
    independent calls can run concurrently.
    """
    produced = await _invoke_tool_collected(
        tool=tool,
        call=call,
        ctx=ctx,
        agent_name=agent_name,
        tracker=tracker,
        hooks=hooks,
        streamed=streamed,
        config=config,
        sink=sink,
        session=session,
    )
    items.extend(produced)


async def _invoke_tool_collected(
    *,
    tool: FunctionTool,
    call: ModelToolCall,
    ctx: RunContext,
    agent_name: str,
    tracker: ToolUseTracker,
    hooks: RunHooks,
    streamed: StreamedRunResult | None,
    config: RunnerConfig,
    sink: "_EmissionSink | None" = None,
    session: SessionProtocol | None = None,
) -> list[Any]:
    """Variant of :func:`_invoke_tool` that returns the produced items.

    Used by the wave-based dispatcher so per-call items can be
    extended into the runner's transcript in deterministic input
    order even when many calls run concurrently.

    Wave 2: when ``sink`` is attached every state transition (tool
    call decided, approval rejected, guardrail rejected, tool output)
    is mirrored as a typed envelope-wrapped emission so the audit
    log captures the same shape the in-memory transcript does. The
    approval path delegates to
    :meth:`brain.kernel.approvals.ApprovalRegistry.request` which
    owns its own ApprovalRequest/ApprovalDecision pairing.
    """
    items: list[Any] = []
    # Approval gate
    if config.approvals is not None or tool.needs_approval:
        needs = await tool.resolve_needs_approval(ctx, call.arguments)
        if needs and config.approvals is not None:
            try:
                response = await config.approvals.request(
                    call_id=call.call_id or f"call_{uuid4().hex[:12]}",
                    tool_name=tool.name,
                    arguments=call.arguments,
                    ctx=ctx,
                    agent_name=agent_name,
                    timeout=config.approval_timeout_s,
                )
            except ValueError:
                # ``request`` raises on duplicate (call_id, tool) keys.
                # Fall back to the lower-level path so legacy upstreams
                # that pre-created the request still work.
                response = await config.approvals.wait_for(
                    call.call_id or "",
                    timeout=config.approval_timeout_s,
                    tool_name=tool.name,
                )
            if not response.approved:
                rejected_call = ToolCallItem(
                    agent_name=agent_name,
                    tool_name=tool.name,
                    arguments=call.arguments,
                    call_id=call.call_id,
                )
                rejected_out = ToolOutputItem(
                    agent_name=agent_name,
                    tool_name=tool.name,
                    success=False,
                    error=f"approval rejected: {response.note or 'no reason given'}",
                    call_id=call.call_id,
                )
                items.append(rejected_call)
                items.append(rejected_out)
                if sink is not None and sink.attached:
                    await sink.emit_batch([rejected_call, rejected_out], source="runner")
                return items

    # Tool input guardrails
    action = await tool.run_input_guardrails(ctx, call.arguments)
    if action is not None and action.is_reject_content:
        rejected_call = ToolCallItem(
            agent_name=agent_name,
            tool_name=tool.name,
            arguments=call.arguments,
            call_id=call.call_id,
        )
        rejected_out = ToolOutputItem(
            agent_name=agent_name,
            tool_name=tool.name,
            success=False,
            error=action.rejection_message or "rejected by input guardrail",
            call_id=call.call_id,
        )
        items.append(rejected_call)
        items.append(rejected_out)
        if sink is not None and sink.attached:
            await sink.emit_batch([rejected_call, rejected_out], source="runner")
        return items
    if action is not None and action.is_raise_exception:
        raise RuntimeError(f"tool {tool.name!r} blocked: {action.reason or 'unspecified'}")

    # Invoke
    call_item = ToolCallItem(
        agent_name=agent_name,
        tool_name=tool.name,
        arguments=call.arguments,
        call_id=call.call_id,
    )
    items.append(call_item)
    if sink is not None and sink.attached:
        await sink.emit(call_item, source="runner")
    if streamed is not None:
        streamed.push(
            ToolStartedEvent(
                agent_name=agent_name,
                tool_name=tool.name,
                tool_args=call.arguments,
                call_id=call.call_id,
            )
        )
    await hooks.on_tool_start(ctx, agent_name, tool.name, call.arguments, call.call_id)
    started = asyncio.get_event_loop().time()
    success = True
    error: str | None = None
    result: Any = None
    # Wave 3B: surface the outer call_id so any agent_as_tool spawn inside
    # this invocation lands a SubagentStartItem.parent_call_id and ledger
    # edge with the right linkage. ContextVar token is reset after invoke
    # to restore the caller's prior value (None for top-level tool calls).
    from brain.kernel.agent_as_tool import reset_outer_call_id, set_outer_call_id

    _outer_call_id_token = set_outer_call_id(call.call_id)
    try:
        result = await tool.invoke(ctx, call.arguments)
    except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
        success = False
        error = str(exc)
    finally:
        try:
            reset_outer_call_id(_outer_call_id_token)
        except Exception:  # noqa: BLE001
            _LOG.debug("outer_call_id reset failed", exc_info=True)
    latency_ms = (asyncio.get_event_loop().time() - started) * 1000.0
    tracker.record(tool.name, success=success, latency_ms=latency_ms)

    # Tool output guardrails (only if successful)
    if success:
        out_action = await tool.run_output_guardrails(ctx, result)
        if out_action is not None and out_action.is_reject_content:
            success = False
            error = out_action.rejection_message or "rejected by output guardrail"
            result = None

    out_item = ToolOutputItem(
        agent_name=agent_name,
        tool_name=tool.name,
        output=result,
        success=success,
        error=error,
        call_id=call.call_id,
    )
    items.append(out_item)
    # ToolOutputItem has no default applier (output values are
    # arbitrary), but persisting it keeps the rollout's pair_tool_calls
    # invariant intact: an audit consumer that pairs by call_id sees
    # both halves of every tool call.
    if sink is not None and sink.attached:
        await sink.emit(out_item, source="runner")
    await hooks.on_tool_end(ctx, agent_name, tool.name, result, call.call_id)
    if streamed is not None:
        streamed.push(
            ToolEndedEvent(
                agent_name=agent_name,
                tool_name=tool.name,
                result=result,
                success=success,
                error=error,
                latency_ms=latency_ms,
                call_id=call.call_id,
            )
        )
    return items
