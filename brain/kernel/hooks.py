"""Pre/post tool-use hook protocols and built-in implementations.

This module hosts **two** complementary hook surfaces:

* The legacy **tool hook protocols** (:class:`PreToolHook`,
  :class:`PostToolHook`) plus their built-in implementations
  (audit log, rate limit, destructive blocker, secret scan, memory
  write validation). These are *sync*, scoped to the
  :class:`brain.kernel.tooling.executor.ToolExecutor`, and matched
  against tool_id globs by :class:`HookRegistry`.

* The **event hook taxonomy** (:class:`HookEvent`, :class:`HookOutcome`,
  :class:`EventHook`, and the per-event ``*Payload`` dataclasses). Ten
  events cover the full run lifecycle so downstream skills (vault
  auto-ingest, audit trail, ExecPolicy) can subscribe to a single,
  typed, async event bus instead of instrumenting every call site.
  Dispatch (parallel fan-out, per-hook timeout, exception isolation,
  abort propagation) lives in
  :class:`brain.kernel.hook_registry.HookRegistry`.

The two surfaces are intentionally separate. Tool hooks gate
*one specific tool call*; event hooks observe *broad lifecycle
transitions*. A given component will use one or the other, rarely
both at once.
"""

from __future__ import annotations

import inspect
import re
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from brain.kernel.contracts import SafetyClass, ToolResult, ToolSpec
from brain.kernel.run_context import RunContext


@runtime_checkable
class PreToolHook(Protocol):
    """Called before tool execution. Return None to proceed with original args.
    Return a modified args dict to override. Raise to cancel execution.

    ``before()`` is for validation + arg transformation only; it must be
    side-effect-free with respect to shared *admission state* (counters, quotas).

    Optional check/commit/rollback contract for stateful admission hooks (e.g. a
    rate limiter). The executor runs a tool in two phases — pure denial checks,
    then atomic reservations + heavy setup — and such a hook participates in
    both:

    * ``check(spec, args, ctx) -> None`` — Phase 1, read-only. Raise to deny if
      already at capacity. Must NOT mutate shared state: a deterministic denial
      is reported here, before any reservation or sandbox setup, so a doomed
      call holds nothing and never blocks a concurrent valid call.
    * ``commit(spec, args, ctx) -> None`` — Phase 2, the atomic reservation,
      taken only once every denial gate has passed (the call is certain to
      execute). Re-checks atomically and raises only on a concurrent race. Must
      be a fast, non-blocking op. It runs after sandbox resolution and before the
      blast-radius reserve, so the only thing held while it runs is the budget
      claim.
    * ``rollback(spec, args, ctx) -> None`` — release a ``commit()`` reservation
      if, later in the same call, a subsequent hook's ``commit()`` denies it or
      the blast-radius reserve loses its concurrent race.

    Pure validators / loggers implement only ``before()``; the executor skips the
    optional methods when absent. Together this upholds *a call that does not
    execute produces no admission side effect and blocks no concurrent valid
    call*.
    """

    def before(
        self,
        spec: ToolSpec,
        args: dict[str, Any],
        ctx: RunContext,
    ) -> dict[str, Any] | None: ...


@runtime_checkable
class PostToolHook(Protocol):
    """Called after tool execution. May annotate or replace the result."""

    def after(
        self,
        spec: ToolSpec,
        result: ToolResult,
        ctx: RunContext,
    ) -> ToolResult: ...


class AuditLogHook:
    """Built-in: writes tool calls to Python logger at DEBUG level."""

    def before(self, spec: ToolSpec, args: dict[str, Any], ctx: RunContext) -> None:
        import logging

        logging.getLogger("brain.kernel.audit").debug(
            "pre_tool tool_id=%s agent=%s trace=%s",
            spec.tool_id,
            ctx.agent_name,
            ctx.trace_id,
        )
        return None

    def after(self, spec: ToolSpec, result: ToolResult, ctx: RunContext) -> ToolResult:
        import logging

        logging.getLogger("brain.kernel.audit").debug(
            "post_tool tool_id=%s success=%s latency_ms=%.1f",
            spec.tool_id,
            result.success,
            result.latency_ms,
        )
        return result


class RateLimitHook:
    """Built-in: enforces per-tool-id rate limits (max N calls per session)."""

    def __init__(self, limits: dict[str, int]) -> None:
        # limits: {"tool_id_pattern": max_calls} — use "*" for a global cap
        self._limits = limits
        self._counts: dict[str, int] = {}
        self._lock = threading.Lock()

    def before(self, spec: ToolSpec, args: dict[str, Any], ctx: RunContext) -> None:
        # Admission is decided in check()/commit(), not here — before() is
        # side-effect-free so a call that cancels later in the pipeline never
        # holds a slot a concurrent valid call needs.
        return None

    def check(self, spec: ToolSpec, args: dict[str, Any], ctx: RunContext) -> None:
        # Read-only admission test (Phase 1). Raise if already at capacity so an
        # over-limit call is denied BEFORE any reservation or sandbox setup, and
        # without mutating the counter (it leaves nothing for a concurrent call
        # to trip over). Does NOT increment — that is commit()'s job.
        with self._lock:
            count = self._counts.get(spec.tool_id, 0)
            limit = self._limits.get(spec.tool_id, self._limits.get("*", 0))
            if limit and count >= limit:
                raise RuntimeError(f"Rate limit exceeded for tool {spec.tool_id} ({count}/{limit})")

    def commit(self, spec: ToolSpec, args: dict[str, Any], ctx: RunContext) -> None:
        # Atomic check-and-reserve (Phase 2), taken only once the call is certain
        # to execute. check() already rejected the deterministic over-limit case;
        # the re-check here loses only on a genuine concurrent race. Fast atomic
        # op — never blocks. Raise to deny.
        with self._lock:
            count = self._counts.get(spec.tool_id, 0)
            limit = self._limits.get(spec.tool_id, self._limits.get("*", 0))
            if limit and count >= limit:
                raise RuntimeError(f"Rate limit exceeded for tool {spec.tool_id} ({count}/{limit})")
            self._counts[spec.tool_id] = count + 1

    def rollback(self, spec: ToolSpec, args: dict[str, Any], ctx: RunContext) -> None:
        """Release a slot reserved in commit() (e.g. a later hook's commit denies)."""
        with self._lock:
            count = self._counts.get(spec.tool_id, 0)
            if count > 0:
                self._counts[spec.tool_id] = count - 1

    def after(self, spec: ToolSpec, result: ToolResult, ctx: RunContext) -> ToolResult:
        return result


_DANGEROUS_COMMAND_PATTERNS = (
    "rm -rf",
    "git reset --hard",
    "git push --force",
    "drop database",
    "truncate table",
    "diskutil erase",
)

_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(api[_-]?key|secret|token|password)\b\s*[:=]\s*['\"]?[^'\"\s]{12,}"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b"),
)


def _flatten_args(value: Any) -> str:
    if isinstance(value, dict):
        return " ".join(f"{key}={_flatten_args(item)}" for key, item in value.items())
    if isinstance(value, list | tuple | set):
        return " ".join(_flatten_args(item) for item in value)
    return str(value)


class DestructiveCommandBlockerHook:
    """Built-in: blocks destructive tool calls before they reach execution.

    Delegates to the Wave 4A :class:`brain.kernel.execpolicy.ExecPolicy`
    so the gate is driven by the declarative ``policies/default.rules``
    file plus any operator overlays under ``~/.secondbrain/policies/``.

    Back-compat tactics, in priority order:

    1. ``spec.safety_class == DESTRUCTIVE`` → block immediately (matches
       the legacy contract; ExecPolicy never sees this class today).
    2. Consult :func:`get_default_policy` and call ``check_tool`` with
       the tool id + arguments. ``FORBIDDEN`` raises the same
       ``RuntimeError`` shape the legacy hook raised; ``PROMPT`` logs a
       warning and continues (the runner's
       :class:`brain.kernel.approvals.ApprovalRegistry` is the UI for
       that decision — the hook is a policy boundary, not a prompter).
    3. If the policy fails to load (missing file, validation error, any
       exception inside the ExecPolicy machinery) we degrade to the
       original hardcoded substring blocklist and log a warning, so
       today's protection is never regressed.
    """

    def before(self, spec: ToolSpec, args: dict[str, Any], ctx: RunContext) -> None:
        if spec.safety_class == SafetyClass.DESTRUCTIVE:
            raise RuntimeError(f"Destructive tool requires explicit approval: {spec.tool_id}")
        try:
            from brain.kernel.execpolicy import Decision, get_default_policy

            policy = get_default_policy()
            decision = policy.check_tool(
                spec.tool_id,
                dict(args) if args else {},
                capabilities=spec.resolved_capabilities()
                if hasattr(spec, "resolved_capabilities")
                else None,
            )
        except Exception as exc:  # noqa: BLE001 — fallback path
            import logging

            logging.getLogger("brain.kernel.execpolicy").warning(
                "ExecPolicy unavailable for %s (%s); falling back to hardcoded blocklist.",
                spec.tool_id,
                exc.__class__.__name__,
            )
            self._legacy_block(args)
            return None

        if decision.decision is Decision.FORBIDDEN:
            justifications = "; ".join(m.justification for m in decision.matched_rules) or (
                "matched a forbidden policy rule"
            )
            raise RuntimeError(f"Destructive command blocked by policy: {justifications}")
        if decision.decision is Decision.PROMPT:
            import logging

            logging.getLogger("brain.kernel.execpolicy").info(
                "Tool %s flagged PROMPT by policy (deferring to ApprovalRegistry): %s",
                spec.tool_id,
                "; ".join(m.justification for m in decision.matched_rules) or "heuristic fallback",
            )
        return None

    def _legacy_block(self, args: dict[str, Any]) -> None:
        """Original substring blocklist preserved as a safety net when the
        ExecPolicy machinery cannot be consulted."""
        arg_text = _flatten_args(args).lower()
        for pattern in _DANGEROUS_COMMAND_PATTERNS:
            if pattern in arg_text:
                raise RuntimeError(f"Destructive command pattern blocked: {pattern}")


class SecretScanHook:
    """Built-in: blocks likely credential material in tool arguments."""

    def before(self, spec: ToolSpec, args: dict[str, Any], ctx: RunContext) -> None:
        arg_text = _flatten_args(args)
        for pattern in _SECRET_PATTERNS:
            if pattern.search(arg_text):
                raise RuntimeError("Potential secret detected in tool arguments.")
        return None


class MemoryWriteValidationHook:
    """Built-in: requires provenance for memory write-like tools."""

    def before(self, spec: ToolSpec, args: dict[str, Any], ctx: RunContext) -> None:
        tool_id = spec.tool_id.lower()
        if "memory" not in tool_id or not any(
            token in tool_id for token in ("write", "save", "add")
        ):
            return None
        has_provenance = any(
            key in args and args.get(key)
            for key in ("provenance", "source", "source_uri", "evidence_refs")
        )
        if not has_provenance:
            raise RuntimeError("Memory writes require provenance or evidence references.")
        return None


# ---------------------------------------------------------------------------
# Event taxonomy.
#
# Ten lifecycle events spanning session boundaries, tool execution,
# permission gating, compaction, subagent spawn/return, prompt
# submission, and run completion. Each event ships with a typed
# :class:`HookPayloadBase` subclass so subscribers get a stable
# interface and don't have to feature-detect dict keys.
#
# Hooks register against a :class:`HookEvent` via
# :func:`brain.kernel.hook_registry.HookRegistry.register_event` and
# fire through the async :meth:`HookRegistry.dispatch`. Three result
# states: ``CONTINUE`` (default), ``FAILED_CONTINUE`` (log + carry on;
# the operation proceeds), and ``FAILED_ABORT`` (operation must stop).
# Hooks may return ``None`` — treated as ``CONTINUE`` — so existing
# un-typed hook functions keep working without modification.
# ---------------------------------------------------------------------------


class HookEvent(StrEnum):
    """Canonical hook event names. String-valued so they serialise cleanly."""

    SESSION_START = "session_start"
    PRE_TOOL_USE = "pre_tool_use"
    POST_TOOL_USE = "post_tool_use"
    PRE_COMPACT = "pre_compact"
    POST_COMPACT = "post_compact"
    USER_PROMPT_SUBMIT = "user_prompt_submit"
    SUBAGENT_START = "subagent_start"
    SUBAGENT_STOP = "subagent_stop"
    PERMISSION_REQUEST = "permission_request"
    STOP = "stop"


class HookResult(StrEnum):
    """Three-state hook outcome — continue, fail-continue, or fail-abort."""

    CONTINUE = "continue"
    FAILED_CONTINUE = "failed_continue"
    FAILED_ABORT = "failed_abort"


@dataclass(frozen=True, slots=True)
class HookOutcome:
    """Outcome of a single hook invocation.

    Returned by :meth:`brain.kernel.hook_registry.HookRegistry.dispatch`
    one per registered hook for the event. ``elapsed_s`` is wall-clock
    seconds the hook (or its wait_for) actually took, so subscribers can
    plot slow hooks.
    """

    result: HookResult
    error: str | None = None
    metadata: dict[str, Any] | None = None
    elapsed_s: float = 0.0

    @property
    def should_abort(self) -> bool:
        """True when the outcome carries the abort signal."""
        return self.result is HookResult.FAILED_ABORT


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True, slots=True)
class HookPayloadBase:
    """Base fields every hook payload carries."""

    event: HookEvent
    run_id: str
    agent_name: str
    ts: str = field(default_factory=_iso_now)


@dataclass(frozen=True, slots=True)
class SessionStartPayload(HookPayloadBase):
    """Fired once at run start (parity with existing ``on_run_start``)."""

    session_id: str = ""
    initial_prompt: str | None = None


@dataclass(frozen=True, slots=True)
class StopPayload(HookPayloadBase):
    """Fired at run end. ``success`` is False when the run terminated via
    :func:`brain.kernel.runner._finalize_failure`."""

    success: bool = True
    final_output: str | None = None
    turn_count: int = 0
    error: str | None = None


@dataclass(frozen=True, slots=True)
class UserPromptSubmitPayload(HookPayloadBase):
    """Fired when a :class:`brain.kernel.items.UserMessageItem` is
    accepted into the session, including the first prompt and any
    subsequent multi-turn additions."""

    prompt: str = ""


@dataclass(frozen=True, slots=True)
class PreToolUsePayload(HookPayloadBase):
    """Fired before tool execution. Mirrors :class:`PreToolHook` but
    typed for the broader event bus."""

    tool_name: str = ""
    call_id: str | None = None
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PostToolUsePayload(HookPayloadBase):
    """Fired after tool execution. Mirrors :class:`PostToolHook`."""

    tool_name: str = ""
    call_id: str | None = None
    success: bool = True
    error: str | None = None
    output: Any = None
    latency_ms: float = 0.0


@dataclass(frozen=True, slots=True)
class PreCompactPayload(HookPayloadBase):
    """Fired before context compaction collapses message ranges.

    ``seq_start`` / ``seq_end`` are the inclusive seq window of items
    that are about to be summarised/dropped. ``tokens_before`` may be
    ``None`` when the compactor cannot cheaply estimate (sessions
    without seq tracking)."""

    reason: str = "context_overflow"
    seq_start: int = 0
    seq_end: int = 0
    tokens_before: int | None = None


@dataclass(frozen=True, slots=True)
class PostCompactPayload(HookPayloadBase):
    """Fired after compaction completes — after the
    :class:`brain.kernel.items.CompactionItem` lands in the session."""

    reason: str = "context_overflow"
    seq_start: int = 0
    seq_end: int = 0
    tokens_before: int | None = None
    tokens_after: int | None = None
    summary_message: str = ""


@dataclass(frozen=True, slots=True)
class SubagentStartPayload(HookPayloadBase):
    """Fired when a subagent is spawned (mirrors
    :class:`brain.kernel.items.SubagentStartItem`)."""

    subagent_name: str = ""
    subagent_session_id: str = ""
    parent_call_id: str | None = None


@dataclass(frozen=True, slots=True)
class SubagentStopPayload(HookPayloadBase):
    """Fired when a subagent returns (mirrors
    :class:`brain.kernel.items.SubagentStopItem`)."""

    subagent_name: str = ""
    subagent_session_id: str = ""
    success: bool = True
    final_output: str | None = None


@dataclass(frozen=True, slots=True)
class PermissionRequestPayload(HookPayloadBase):
    """Fired when an approval is solicited (mirrors
    :class:`brain.kernel.items.ApprovalRequestItem`).

    Note: this is observation-only — the decision still belongs to
    :class:`brain.kernel.approvals.ApprovalRegistry`. Subscribers that
    return :data:`HookResult.FAILED_ABORT` will abort the surrounding
    operation, but they do *not* synthesise an approval decision."""

    tool_name: str = ""
    call_id: str = ""
    arguments: dict[str, Any] = field(default_factory=dict)
    justification: str | None = None


# Authoritative event → payload type map. Exhaustive by construction:
# the test suite asserts every :class:`HookEvent` value is keyed here.
_EVENT_PAYLOAD_TYPES: dict[HookEvent, type[HookPayloadBase]] = {
    HookEvent.SESSION_START: SessionStartPayload,
    HookEvent.PRE_TOOL_USE: PreToolUsePayload,
    HookEvent.POST_TOOL_USE: PostToolUsePayload,
    HookEvent.PRE_COMPACT: PreCompactPayload,
    HookEvent.POST_COMPACT: PostCompactPayload,
    HookEvent.USER_PROMPT_SUBMIT: UserPromptSubmitPayload,
    HookEvent.SUBAGENT_START: SubagentStartPayload,
    HookEvent.SUBAGENT_STOP: SubagentStopPayload,
    HookEvent.PERMISSION_REQUEST: PermissionRequestPayload,
    HookEvent.STOP: StopPayload,
}


def event_payload_type(event: HookEvent) -> type[HookPayloadBase]:
    """Return the payload dataclass for *event*. Useful for tests + tooling."""
    return _EVENT_PAYLOAD_TYPES[event]


def all_event_payload_types() -> dict[HookEvent, type[HookPayloadBase]]:
    """Return a shallow copy of the full event → payload mapping."""
    return dict(_EVENT_PAYLOAD_TYPES)


# A registered event-hook callable. May be sync *or* async; the
# registry awaits or threads as appropriate. Returning ``None`` is the
# documented back-compat path → coerced to :data:`HookResult.CONTINUE`.
EventHookFn = Callable[[HookPayloadBase], HookResult | HookOutcome | None | Awaitable[Any]]


@runtime_checkable
class EventHook(Protocol):
    """Object-style hook — exposes a single ``__call__(payload)``."""

    def __call__(
        self, payload: HookPayloadBase
    ) -> HookResult | HookOutcome | None | Awaitable[Any]: ...


def is_async_hook(hook: EventHookFn | EventHook) -> bool:
    """Return True if *hook* should be awaited rather than threaded.

    Detects both ``async def`` callables and objects whose ``__call__``
    is a coroutine function. Falls back to ``False`` on introspection
    errors — the dispatcher then runs the hook synchronously via
    ``asyncio.to_thread`` and still respects the per-hook timeout.
    """
    try:
        target = hook.__call__ if not inspect.isfunction(hook) else hook
        return inspect.iscoroutinefunction(target)
    except Exception:  # noqa: BLE001 — fail-soft, prefer thread offload
        return False


def coerce_hook_return(value: Any, *, elapsed_s: float) -> HookOutcome:
    """Coerce a hook return value into a :class:`HookOutcome`.

    Back-compat tactic: a hook that returns ``None`` is treated as
    :data:`HookResult.CONTINUE`. A bare :class:`HookResult` is wrapped
    into a :class:`HookOutcome`. An existing :class:`HookOutcome` is
    passed through (its own ``elapsed_s`` wins to preserve any
    sub-measurement the hook made)."""
    if value is None:
        return HookOutcome(result=HookResult.CONTINUE, elapsed_s=elapsed_s)
    if isinstance(value, HookOutcome):
        # Replace zero elapsed_s with the measured value so callers
        # always see *some* timing data.
        if value.elapsed_s == 0.0:
            return HookOutcome(
                result=value.result,
                error=value.error,
                metadata=value.metadata,
                elapsed_s=elapsed_s,
            )
        return value
    if isinstance(value, HookResult):
        return HookOutcome(result=value, elapsed_s=elapsed_s)
    # Last-resort: treat truthy non-None as CONTINUE (don't fabricate
    # an abort from a stray int/bool). This is intentionally permissive
    # for migration safety.
    return HookOutcome(result=HookResult.CONTINUE, elapsed_s=elapsed_s)
