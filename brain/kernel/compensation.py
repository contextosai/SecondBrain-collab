"""Typed-verdict compensation dispatch for tool-action failures (Survival Layer).

The error classifier (:mod:`brain.kernel.error_classifier`) answers *what
failed* — a typed :class:`ErrorKind`. This module answers *what to do about
it*, and they are kept as two separate layers on purpose: different failures
need different next actions, and collapsing them is how a blind retry loop
re-issues a refund that already drained the wallet.

The two-layer shape mirrors the ContextOS "Failure Playbooks" design:

* :func:`verdict_for` — derive the verdict from a :class:`ToolResult`
  (executor path, via :class:`ToolErrorCode`) or a raised exception (provider
  path, via the classifier). One taxonomy, both sources.
* :data:`PLAYBOOK` — the typed verdict → :class:`CompensationAction` map.
* :class:`CompensationDispatcher` — executes the playbook and returns a typed
  :class:`DispatchOutcome`. It is *pure and injectable*: actions with side
  effects (refresh evidence, escalate, reverse) run through caller-supplied
  callables, and degrade to a directive outcome when none is given — so the
  core decision logic is deterministic and unit-testable without a live runner
  (the same shape as :class:`~brain.kernel.retry_policy.ModelRetryPolicy`,
  which returns a typed decision rather than sleeping itself).

The crucial safety property is the **reversal-token guard**: a reversal never
fires without a paired token. In SecondBrain the token *is* the reversibility layer's
:class:`~brain.kernel.contracts.MutationRef`, recorded in the
:class:`~brain.kernel.reversibility.MutationStore`. No MutationRef ⇒ no
reversal, ever.

This module does **not** drive the post-hoc Recovery Loop (watching a
successful action's assumptions go stale) — that is Slice B2. It only
classifies, maps, and dispatches a *single* failure on request.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Literal

from brain.kernel.contracts import MutationRef, MutationState, ToolErrorCode, ToolResult
from brain.kernel.error_classifier import ErrorClassifier, ErrorKind, default_classifier
from brain.kernel.reversibility import MutationStore
from brain.kernel.retry_policy import BackoffSettings, NormalizedModelError
from brain.kernel.run_context import RunContext

logger = logging.getLogger(__name__)

__all__ = [
    "CompensationAction",
    "CompensationDispatcher",
    "DispatchOutcome",
    "PLAYBOOK",
    "verdict_for",
]


# ---------------------------------------------------------------------------
# Compensation actions (the "what to do" layer)
# ---------------------------------------------------------------------------


class CompensationAction(str, Enum):
    """The typed next action for a classified tool failure.

    Deliberately *separate* from :class:`~brain.kernel.error_classifier.ErrorAction`,
    which is the provider/model-call response (retry / fallback_provider).
    Tool-failure compensation is a different concern with its own verbs.
    """

    RETRY_WITH_BACKOFF = "retry_with_backoff"
    """Transient — retry after an exponential-backoff delay."""

    REFRESH_EVIDENCE = "refresh_evidence"
    """Context went stale — re-retrieve evidence, then retry once. Never a blind retry."""

    DEPRECATE_AND_REPLAN = "deprecate_and_replan"
    """The call is dead (duplicate already processed, or a contract violation) —
    drop it from the plan and let the planner choose a new path. Never retried."""

    ESCALATE_TO_HUMAN = "escalate_to_human"
    """A policy/safety decision the model cannot work around — route to a human."""

    ISSUE_REVERSAL = "issue_reversal"
    """Undo a prior committed mutation (only ever via the reversal-token guard)."""

    FAIL_FAST = "fail_fast"
    """Not recoverable by any compensation — stop."""


# The typed verdict → compensation map. This is the whole point of the module:
# each failure kind gets a *specific* next action. Two routings matter most and
# are the ones a generic retry loop gets wrong:
#   * IDEMPOTENCY_CONFLICT → DEPRECATE_AND_REPLAN (assume upstream success;
#     retrying is the double-refund bug).
#   * EVIDENCE_STALE → REFRESH_EVIDENCE (refresh first; a blind retry just fails
#     again against the same stale snapshot).
PLAYBOOK: dict[ErrorKind, CompensationAction] = {
    ErrorKind.TIMEOUT: CompensationAction.RETRY_WITH_BACKOFF,
    ErrorKind.TRANSIENT_NETWORK: CompensationAction.RETRY_WITH_BACKOFF,
    ErrorKind.RATE_LIMITED: CompensationAction.RETRY_WITH_BACKOFF,
    ErrorKind.SERVER: CompensationAction.RETRY_WITH_BACKOFF,
    ErrorKind.IDEMPOTENCY_CONFLICT: CompensationAction.DEPRECATE_AND_REPLAN,
    ErrorKind.EVIDENCE_STALE: CompensationAction.REFRESH_EVIDENCE,
    ErrorKind.VALIDATION: CompensationAction.DEPRECATE_AND_REPLAN,
    ErrorKind.POLICY_DENIED: CompensationAction.ESCALATE_TO_HUMAN,
    ErrorKind.CONTENT_FILTER: CompensationAction.ESCALATE_TO_HUMAN,
    ErrorKind.REFUSAL: CompensationAction.ESCALATE_TO_HUMAN,
    ErrorKind.AUTH: CompensationAction.FAIL_FAST,
    ErrorKind.BUDGET_EXHAUSTED: CompensationAction.FAIL_FAST,
    ErrorKind.UNKNOWN: CompensationAction.FAIL_FAST,
}


# ---------------------------------------------------------------------------
# Verdict derivation (unifies the two failure representations)
# ---------------------------------------------------------------------------

# Executor failures arrive as a ToolErrorCode on a ToolResult; provider
# failures arrive as a raised exception. Map the former directly; defer the
# latter to the classifier.
_TOOL_ERROR_TO_KIND: dict[ToolErrorCode, ErrorKind] = {
    ToolErrorCode.PERMISSION_DENIED: ErrorKind.POLICY_DENIED,
    ToolErrorCode.TIMEOUT: ErrorKind.TIMEOUT,
    ToolErrorCode.NETWORK_ERROR: ErrorKind.TRANSIENT_NETWORK,
    ToolErrorCode.RATE_LIMITED: ErrorKind.RATE_LIMITED,
    ToolErrorCode.VALIDATION_ERROR: ErrorKind.VALIDATION,
    ToolErrorCode.BUDGET_EXCEEDED: ErrorKind.BUDGET_EXHAUSTED,
    # A tool that vanished or is unavailable can't be retried into existence —
    # treat as a contract problem to replan around, not a transient blip.
    ToolErrorCode.NOT_FOUND: ErrorKind.VALIDATION,
    ToolErrorCode.UNAVAILABLE: ErrorKind.VALIDATION,
    ToolErrorCode.UNEXPECTED: ErrorKind.UNKNOWN,
}

# Message fragments that re-route a coarse executor error code to a finer
# tool-result verdict (idempotency / stale evidence surface as messages, not
# distinct ToolErrorCodes).
_IDEMPOTENCY_FRAGMENTS = ("idempotenc", "duplicate", "already processed", "already exists")
_STALE_FRAGMENTS = ("stale", "version mismatch", "precondition failed", "etag", "out of date")


def verdict_for(
    result: ToolResult | None = None,
    exc: BaseException | None = None,
    *,
    classifier: ErrorClassifier | None = None,
) -> ErrorKind:
    """Derive the typed verdict for a failed tool call.

    Prefers the structured :class:`ToolErrorCode` on *result*; for raised
    exceptions defers to the error classifier. In both cases the message is
    re-checked for idempotency / stale-evidence fragments, since those surface
    as text rather than as a dedicated error code.
    """
    if result is not None and result.error_code is not None:
        message = (result.error_message or "").lower()
        # Message-level fine verdicts win — idempotency/stale surface as text,
        # not as dedicated error codes.
        if any(sig in message for sig in _IDEMPOTENCY_FRAGMENTS):
            return ErrorKind.IDEMPOTENCY_CONFLICT
        if any(sig in message for sig in _STALE_FRAGMENTS):
            return ErrorKind.EVIDENCE_STALE
        mapped = _TOOL_ERROR_TO_KIND.get(result.error_code, ErrorKind.UNKNOWN)
        # The executor wraps raised tool exceptions as UNEXPECTED → UNKNOWN.
        # Let the classifier read the message so policy/refusal/content-filter
        # failures that surfaced as exceptions still get a precise verdict.
        if mapped is ErrorKind.UNKNOWN and result.error_message:
            return (
                (classifier or default_classifier())
                .classify(normalized=NormalizedModelError(message=result.error_message))
                .kind
            )
        return mapped

    if exc is not None:
        return (classifier or default_classifier()).classify(exc).kind

    # Failed result with no error_code and no exception — message-only.
    message = (result.error_message or "").lower() if result is not None else ""
    if any(sig in message for sig in _IDEMPOTENCY_FRAGMENTS):
        return ErrorKind.IDEMPOTENCY_CONFLICT
    if any(sig in message for sig in _STALE_FRAGMENTS):
        return ErrorKind.EVIDENCE_STALE
    return ErrorKind.UNKNOWN


# ---------------------------------------------------------------------------
# Dispatch outcome
# ---------------------------------------------------------------------------

DispatchKind = Literal[
    "retry_scheduled",
    "evidence_refreshed",
    "succeeded_after_compensation",
    "deprecated",
    "escalated",
    "reversed",
    "reversal_refused",
    "exhausted",
    "failed",
]


@dataclass(frozen=True)
class DispatchOutcome:
    """The typed result of dispatching one failure through the playbook."""

    kind: DispatchKind
    verdict: ErrorKind
    action: CompensationAction
    attempts: int = 0
    delay_s: float = 0.0
    mutation_id: str = ""
    detail: str = ""


# Caller-supplied side-effecting hooks. Each is optional; absent ⇒ the
# dispatcher returns a directive outcome rather than executing.
RefreshEvidenceFn = Callable[[RunContext, str, dict[str, Any]], None]
EscalateFn = Callable[[RunContext, str, ErrorKind, str], None]
ReversalExecutor = Callable[[MutationRef], bool]


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------


@dataclass
class CompensationDispatcher:
    """Execute the typed verdict → compensation playbook for a single failure.

    Construct once and reuse. The dispatcher itself only *reads* the playbook
    and performs reversals through the injected ``reversal_executor`` + the
    :class:`MutationStore` guard; retries/refreshes/escalations are returned as
    directives (or run through injected callables) so the core stays
    deterministic and testable.
    """

    backoff: BackoffSettings = field(default_factory=BackoffSettings)
    max_retries: int = 3
    mutation_store: MutationStore | None = None
    classifier: ErrorClassifier | None = None
    event_log: Any = None
    # How long a concurrent loser waits for the winning reversal to reach a
    # terminal state before escalating (seconds). Bounded so it never hangs.
    reversal_wait_s: float = 2.0

    def dispatch(
        self,
        ctx: RunContext,
        *,
        tool_id: str,
        call_id: str,
        args: dict[str, Any],
        result: ToolResult | None = None,
        exc: BaseException | None = None,
        attempt: int = 0,
        refresh_evidence_fn: RefreshEvidenceFn | None = None,
        escalate_fn: EscalateFn | None = None,
        reversal_executor: ReversalExecutor | None = None,
    ) -> DispatchOutcome:
        """Classify the failure and run the mapped compensation."""
        verdict = verdict_for(result, exc, classifier=self.classifier)
        action = PLAYBOOK.get(verdict, CompensationAction.FAIL_FAST)
        message = (result.error_message if result is not None else None) or (
            str(exc) if exc is not None else ""
        )

        if action is CompensationAction.RETRY_WITH_BACKOFF:
            return self._retry(verdict, action, attempt)

        if action is CompensationAction.REFRESH_EVIDENCE:
            if refresh_evidence_fn is not None:
                refresh_evidence_fn(ctx, tool_id, args)
                return DispatchOutcome(
                    kind="evidence_refreshed",
                    verdict=verdict,
                    action=action,
                    attempts=attempt + 1,
                    detail="evidence refreshed; caller should retry once",
                )
            # No refresher wired — degrade to a (single) backoff retry directive
            # rather than a blind immediate retry.
            return self._retry(verdict, action, attempt)

        if action is CompensationAction.DEPRECATE_AND_REPLAN:
            return DispatchOutcome(
                kind="deprecated",
                verdict=verdict,
                action=action,
                attempts=attempt,
                detail=message or "call deprecated; replan without it",
            )

        if action is CompensationAction.ESCALATE_TO_HUMAN:
            if escalate_fn is not None:
                escalate_fn(ctx, tool_id, verdict, message)
            return DispatchOutcome(
                kind="escalated",
                verdict=verdict,
                action=action,
                attempts=attempt,
                detail=message or "escalated to human",
            )

        if action is CompensationAction.ISSUE_REVERSAL:
            # No verdict maps here today; reversals are driven explicitly via
            # issue_reversal(). Kept exhaustive so a future routing can't fall
            # through silently.
            return self.issue_reversal(ctx, call_id=call_id, reversal_executor=reversal_executor)

        # FAIL_FAST
        return DispatchOutcome(
            kind="failed",
            verdict=verdict,
            action=action,
            attempts=attempt,
            detail=message or "unrecoverable",
        )

    def _retry(
        self, verdict: ErrorKind, action: CompensationAction, attempt: int
    ) -> DispatchOutcome:
        if attempt >= self.max_retries:
            return DispatchOutcome(
                kind="exhausted",
                verdict=verdict,
                action=action,
                attempts=attempt,
                detail=f"retry budget exhausted after {attempt} attempt(s)",
            )
        return DispatchOutcome(
            kind="retry_scheduled",
            verdict=verdict,
            action=action,
            attempts=attempt + 1,
            delay_s=self.backoff.delay_for(attempt + 1),
        )

    # ------------------------------------------------------------------
    # Reversal — the token guard
    # ------------------------------------------------------------------

    def issue_reversal(
        self,
        ctx: RunContext,
        *,
        call_id: str,
        reversal_executor: ReversalExecutor | None = None,
    ) -> DispatchOutcome:
        """Undo a prior committed mutation — but only with a paired token.

        The reversal-token guard: a reversal **never** fires without a
        :class:`MutationRef` recorded for *call_id* and still inside its
        reversal window. No store, no matching mutation, or an expired window
        ⇒ ``reversal_refused`` (and a ``reversal_refused`` event). Found ⇒
        transition COMMITTED/REVERSAL_AVAILABLE → COMPENSATING, run the
        executor, then → COMPENSATED / COMPENSATION_FAILED. Idempotency is the
        store's job (one row per mutation_id), so a double-dispatch can't
        double-compensate.
        """
        mutation = self._find_in_window_mutation(ctx, call_id)
        if mutation is None:
            self._emit_event(
                "reversal_refused",
                ctx,
                {"call_id": call_id, "reason": "no in-window MutationRef (token) for call"},
            )
            return DispatchOutcome(
                kind="reversal_refused",
                verdict=ErrorKind.UNKNOWN,
                action=CompensationAction.ISSUE_REVERSAL,
                detail="no paired reversal token; reversal refused",
            )

        # Idempotency guard — only mutations that have NOT yet been compensated
        # are actionable. A re-dispatch of an already-compensated (or
        # in-flight / failed / expired) mutation is a no-op that NEVER runs the
        # executor again, so a double dispatch can't double-compensate.
        # Terminal fast-path: a reversal that already finished is an idempotent
        # no-op reporting its *real* outcome (never the executor re-run). An
        # in-flight COMPENSATING is NOT terminal — its outcome is unknown, so it
        # falls through to the CAS below and then waits for the true result
        # rather than guessing "reversed".
        if mutation.state in (MutationState.COMPENSATED, MutationState.COMPENSATION_FAILED):
            return self._terminal_outcome(mutation.mutation_id, mutation.state, source="already")
        if mutation.state not in (
            MutationState.COMMITTED,
            MutationState.REVERSAL_AVAILABLE,
            MutationState.COMPENSATING,
        ):
            # PLANNED / PENDING_COMMIT / REVERSAL_EXPIRED / MANUAL_RESOLUTION —
            # not reversible from here.
            return DispatchOutcome(
                kind="reversal_refused",
                verdict=ErrorKind.UNKNOWN,
                action=CompensationAction.ISSUE_REVERSAL,
                mutation_id=mutation.mutation_id,
                detail=f"mutation not reversible in state {mutation.state.value}",
            )

        if reversal_executor is None:
            return DispatchOutcome(
                kind="reversal_refused",
                verdict=ErrorKind.UNKNOWN,
                action=CompensationAction.ISSUE_REVERSAL,
                mutation_id=mutation.mutation_id,
                detail="reversal token present but no executor supplied",
            )

        # Concurrency guard: atomically claim the mutation with a compare-and-set
        # (COMMITTED/REVERSAL_AVAILABLE → COMPENSATING). Of two concurrent
        # dispatches exactly one wins the claim and runs the executor; the loser
        # gets a no-op. The earlier state check above is only a sequential
        # fast-path — this CAS is what makes "compensate exactly once" hold under
        # concurrency. (When no store is wired there is nothing to race on.)
        store = self.mutation_store
        if store is not None and not store.compare_and_set_state(
            mutation.mutation_id,
            (MutationState.COMMITTED, MutationState.REVERSAL_AVAILABLE),
            MutationState.COMPENSATING,
        ):
            # Lost the claim (another dispatch is compensating, or already did).
            # Do NOT guess success — wait for the winner's real terminal outcome
            # and report that. Executor is never re-run on this path.
            return self._await_terminal_outcome(store, mutation.mutation_id)
        try:
            ok = bool(reversal_executor(mutation))
        except Exception as exc:  # noqa: BLE001  # surface as a failed compensation
            ok = False
            logger.debug("reversal executor raised for %s", mutation.mutation_id, exc_info=True)
            self._emit_event(
                "reversal_failed",
                ctx,
                {"mutation_id": mutation.mutation_id, "error": str(exc)},
            )

        new_state = MutationState.COMPENSATED if ok else MutationState.COMPENSATION_FAILED
        if store is not None:
            store.transition(mutation.mutation_id, new_state)
        return DispatchOutcome(
            kind="reversed" if ok else "failed",
            verdict=ErrorKind.UNKNOWN,
            action=CompensationAction.ISSUE_REVERSAL,
            mutation_id=mutation.mutation_id,
            detail="compensated" if ok else "compensation failed",
        )

    def _terminal_outcome(
        self, mutation_id: str, state: MutationState, *, source: str
    ) -> DispatchOutcome:
        """Map a *terminal* mutation state to its outcome (no executor run)."""
        reversed_ok = state is MutationState.COMPENSATED
        return DispatchOutcome(
            kind="reversed" if reversed_ok else "failed",
            verdict=ErrorKind.UNKNOWN,
            action=CompensationAction.ISSUE_REVERSAL,
            mutation_id=mutation_id,
            detail=f"{source} {state.value}; idempotent no-op (executor not re-run)",
        )

    def _await_terminal_outcome(self, store: MutationStore, mutation_id: str) -> DispatchOutcome:
        """Wait (bounded) for a concurrently-running reversal to finish, then
        report its *real* terminal outcome — never a premature success.

        On timeout the winner is still in flight; return ``escalated`` (a
        non-success outcome) rather than guessing.
        """
        deadline = time.monotonic() + self.reversal_wait_s
        while time.monotonic() < deadline:
            state = store.state_of(mutation_id)
            if state in (MutationState.COMPENSATED, MutationState.COMPENSATION_FAILED):
                return self._terminal_outcome(mutation_id, state, source="concurrent dispatch")
            time.sleep(0.005)
        return DispatchOutcome(
            kind="escalated",
            verdict=ErrorKind.UNKNOWN,
            action=CompensationAction.ISSUE_REVERSAL,
            mutation_id=mutation_id,
            detail="concurrent reversal still in flight after wait; escalated (executor not re-run)",
        )

    def _find_in_window_mutation(self, ctx: RunContext, call_id: str) -> MutationRef | None:
        if self.mutation_store is None:
            return None
        for mutation in self.mutation_store.query(run_id=ctx.run_id, in_window=True):
            if mutation.original_call_id == call_id:
                return mutation
        return None

    def _emit_event(self, event_type: str, ctx: RunContext, payload: dict[str, Any]) -> None:
        if self.event_log is None:
            return
        try:
            self.event_log.log_event(
                event_type=f"compensation.{event_type}",
                actor="system",
                inputs={"run_id": ctx.run_id, **payload},
                outputs={},
                status="completed",
            )
        except Exception:  # noqa: BLE001  # silent-ok: audit emit is best-effort
            logger.debug("failed to emit compensation event %s", event_type, exc_info=True)
