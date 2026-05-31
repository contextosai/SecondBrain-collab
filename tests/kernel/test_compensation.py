"""Tests for Wave 5B-1 — typed-verdict compensation dispatch.

Covers the four guarantees:
  1. The verdict taxonomy distinguishes idempotency / stale-evidence / policy
     from generic transient failures (the classifier extension).
  2. verdict_for unifies the two failure representations (ToolErrorCode on a
     ToolResult, and raised exceptions via the classifier).
  3. The PLAYBOOK routes each verdict to a *specific* compensation — most
     importantly idempotency_conflict -> deprecate (NOT retry) and
     evidence_stale -> refresh (NOT a blind retry).
  4. A reversal NEVER fires without a paired MutationRef token (the guard).
"""

from __future__ import annotations

import pytest

from brain.kernel.compensation import (
    PLAYBOOK,
    CompensationAction,
    CompensationDispatcher,
    verdict_for,
)
from brain.kernel.contracts import (
    MutationRef,
    MutationState,
    ReversalClass,
    ToolErrorCode,
    ToolResult,
)
from brain.kernel.error_classifier import ErrorKind, default_classifier
from brain.kernel.retry_policy import BackoffSettings, NormalizedModelError
from brain.kernel.reversibility import MutationStore
from brain.kernel.run_context import RunContext


def _err(code: ToolErrorCode, msg: str = "") -> ToolResult:
    return ToolResult.error("t.x", code, msg)


# ---------------------------------------------------------------------------
# Classifier extension
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "normalized,expected",
    [
        (NormalizedModelError(status_code=409), ErrorKind.IDEMPOTENCY_CONFLICT),
        (
            NormalizedModelError(message="Duplicate request already processed"),
            ErrorKind.IDEMPOTENCY_CONFLICT,
        ),
        (NormalizedModelError(status_code=412), ErrorKind.EVIDENCE_STALE),
        (NormalizedModelError(message="ETag version mismatch"), ErrorKind.EVIDENCE_STALE),
        (NormalizedModelError(message="Action denied by policy gateway"), ErrorKind.POLICY_DENIED),
        # existing rules must still win where they should
        (NormalizedModelError(status_code=401), ErrorKind.AUTH),
        (NormalizedModelError(status_code=500), ErrorKind.SERVER),
        (NormalizedModelError(status_code=429), ErrorKind.RATE_LIMITED),
    ],
)
def test_classifier_new_and_existing_rules(normalized, expected):
    assert default_classifier().classify(normalized=normalized).kind is expected


# ---------------------------------------------------------------------------
# verdict_for — unifying the two representations
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "code,expected",
    [
        (ToolErrorCode.PERMISSION_DENIED, ErrorKind.POLICY_DENIED),
        (ToolErrorCode.TIMEOUT, ErrorKind.TIMEOUT),
        (ToolErrorCode.NETWORK_ERROR, ErrorKind.TRANSIENT_NETWORK),
        (ToolErrorCode.RATE_LIMITED, ErrorKind.RATE_LIMITED),
        (ToolErrorCode.VALIDATION_ERROR, ErrorKind.VALIDATION),
        (ToolErrorCode.BUDGET_EXCEEDED, ErrorKind.BUDGET_EXHAUSTED),
        (ToolErrorCode.NOT_FOUND, ErrorKind.VALIDATION),
        (ToolErrorCode.UNAVAILABLE, ErrorKind.VALIDATION),
        (ToolErrorCode.UNEXPECTED, ErrorKind.UNKNOWN),
    ],
)
def test_verdict_for_tool_error_codes(code, expected):
    assert verdict_for(_err(code)) is expected


def test_verdict_for_message_reroutes_to_fine_verdict():
    # idempotency / stale surface as message text even under a coarse code
    assert verdict_for(_err(ToolErrorCode.UNEXPECTED, "already processed")) is (
        ErrorKind.IDEMPOTENCY_CONFLICT
    )
    assert verdict_for(_err(ToolErrorCode.UNEXPECTED, "stale etag")) is ErrorKind.EVIDENCE_STALE


def test_verdict_for_unexpected_falls_back_to_classifier():
    # the executor wraps raised exceptions as UNEXPECTED; the message should
    # still recover a precise verdict
    assert verdict_for(_err(ToolErrorCode.UNEXPECTED, "denied by policy")) is (
        ErrorKind.POLICY_DENIED
    )
    assert verdict_for(_err(ToolErrorCode.UNEXPECTED, "model refused to comply")) is (
        ErrorKind.REFUSAL
    )
    assert verdict_for(_err(ToolErrorCode.UNEXPECTED, "kaboom")) is ErrorKind.UNKNOWN


def test_verdict_for_exception_path():
    assert verdict_for(exc=TimeoutError("slow")) is ErrorKind.TIMEOUT


# ---------------------------------------------------------------------------
# PLAYBOOK — the headline routings
# ---------------------------------------------------------------------------


def test_idempotency_conflict_never_retries():
    # The double-refund guard: a duplicate already processed must be deprecated,
    # not retried.
    assert PLAYBOOK[ErrorKind.IDEMPOTENCY_CONFLICT] is CompensationAction.DEPRECATE_AND_REPLAN
    assert PLAYBOOK[ErrorKind.IDEMPOTENCY_CONFLICT] is not CompensationAction.RETRY_WITH_BACKOFF


def test_evidence_stale_refreshes_not_blind_retry():
    assert PLAYBOOK[ErrorKind.EVIDENCE_STALE] is CompensationAction.REFRESH_EVIDENCE


@pytest.mark.parametrize(
    "kind,action",
    [
        (ErrorKind.TIMEOUT, CompensationAction.RETRY_WITH_BACKOFF),
        (ErrorKind.TRANSIENT_NETWORK, CompensationAction.RETRY_WITH_BACKOFF),
        (ErrorKind.RATE_LIMITED, CompensationAction.RETRY_WITH_BACKOFF),
        (ErrorKind.SERVER, CompensationAction.RETRY_WITH_BACKOFF),
        (ErrorKind.VALIDATION, CompensationAction.DEPRECATE_AND_REPLAN),
        (ErrorKind.POLICY_DENIED, CompensationAction.ESCALATE_TO_HUMAN),
        (ErrorKind.CONTENT_FILTER, CompensationAction.ESCALATE_TO_HUMAN),
        (ErrorKind.REFUSAL, CompensationAction.ESCALATE_TO_HUMAN),
        (ErrorKind.AUTH, CompensationAction.FAIL_FAST),
        (ErrorKind.BUDGET_EXHAUSTED, CompensationAction.FAIL_FAST),
        (ErrorKind.UNKNOWN, CompensationAction.FAIL_FAST),
    ],
)
def test_playbook_routings(kind, action):
    assert PLAYBOOK[kind] is action


# ---------------------------------------------------------------------------
# Dispatch outcomes
# ---------------------------------------------------------------------------


@pytest.fixture()
def ctx() -> RunContext:
    return RunContext()


def test_dispatch_retry_then_exhaust(ctx):
    d = CompensationDispatcher(max_retries=2, backoff=BackoffSettings(jitter=False))
    first = d.dispatch(
        ctx, tool_id="t", call_id="c", args={}, result=_err(ToolErrorCode.TIMEOUT), attempt=0
    )
    assert first.kind == "retry_scheduled"
    assert first.delay_s > 0
    exhausted = d.dispatch(
        ctx, tool_id="t", call_id="c", args={}, result=_err(ToolErrorCode.TIMEOUT), attempt=2
    )
    assert exhausted.kind == "exhausted"


def test_dispatch_idempotency_deprecates(ctx):
    d = CompensationDispatcher()
    out = d.dispatch(
        ctx,
        tool_id="t",
        call_id="c",
        args={},
        result=_err(ToolErrorCode.UNEXPECTED, "already processed"),
    )
    assert out.kind == "deprecated"
    assert out.verdict is ErrorKind.IDEMPOTENCY_CONFLICT


def test_dispatch_evidence_stale_refreshes(ctx):
    calls: list[tuple] = []
    d = CompensationDispatcher()
    out = d.dispatch(
        ctx,
        tool_id="t",
        call_id="c",
        args={"a": 1},
        result=_err(ToolErrorCode.UNEXPECTED, "stale etag"),
        refresh_evidence_fn=lambda c, t, a: calls.append((t, a)),
    )
    assert out.kind == "evidence_refreshed"
    assert calls == [("t", {"a": 1})]


def test_dispatch_evidence_stale_without_refresher_degrades_to_retry(ctx):
    d = CompensationDispatcher()
    out = d.dispatch(
        ctx,
        tool_id="t",
        call_id="c",
        args={},
        result=_err(ToolErrorCode.UNEXPECTED, "version mismatch"),
        attempt=0,
    )
    assert out.kind == "retry_scheduled"  # never a blind immediate retry


def test_dispatch_policy_escalates(ctx):
    seen: list[ErrorKind] = []
    d = CompensationDispatcher()
    out = d.dispatch(
        ctx,
        tool_id="t",
        call_id="c",
        args={},
        result=_err(ToolErrorCode.PERMISSION_DENIED),
        escalate_fn=lambda c, t, v, m: seen.append(v),
    )
    assert out.kind == "escalated"
    assert seen == [ErrorKind.POLICY_DENIED]


def test_dispatch_fail_fast(ctx):
    d = CompensationDispatcher()
    out = d.dispatch(
        ctx, tool_id="t", call_id="c", args={}, result=_err(ToolErrorCode.BUDGET_EXCEEDED)
    )
    assert out.kind == "failed"


# ---------------------------------------------------------------------------
# Reversal-token guard
# ---------------------------------------------------------------------------


def _in_window_ref(call_id: str = "c1") -> MutationRef:
    return MutationRef(
        original_call_id=call_id,
        tool_id="pay.refund",
        reversal_class=ReversalClass.COMPENSABLE,
        idempotency_key="idem_k",
        reversal_expires_at="2999-01-01T00:00:00+00:00",
        state=MutationState.REVERSAL_AVAILABLE,
    )


def test_reversal_refused_without_token(ctx):
    store = MutationStore(":memory:")
    d = CompensationDispatcher(mutation_store=store)
    out = d.issue_reversal(ctx, call_id="c1", reversal_executor=lambda m: True)
    assert out.kind == "reversal_refused"


def test_reversal_refused_without_store(ctx):
    d = CompensationDispatcher()  # no store at all
    out = d.issue_reversal(ctx, call_id="c1", reversal_executor=lambda m: True)
    assert out.kind == "reversal_refused"


def test_reversal_succeeds_with_token_and_transitions(ctx):
    store = MutationStore(":memory:")
    store.emit(_in_window_ref("c1"), run_id=ctx.run_id)
    d = CompensationDispatcher(mutation_store=store)
    out = d.issue_reversal(ctx, call_id="c1", reversal_executor=lambda m: True)
    assert out.kind == "reversed"
    assert store.query(run_id=ctx.run_id)[0].state is MutationState.COMPENSATED


def test_reversal_failure_marks_compensation_failed(ctx):
    store = MutationStore(":memory:")
    store.emit(_in_window_ref("c1"), run_id=ctx.run_id)
    d = CompensationDispatcher(mutation_store=store)
    out = d.issue_reversal(ctx, call_id="c1", reversal_executor=lambda m: False)
    assert out.kind == "failed"
    assert store.query(run_id=ctx.run_id)[0].state is MutationState.COMPENSATION_FAILED


def test_reversal_executor_exception_is_compensation_failed(ctx):
    store = MutationStore(":memory:")
    store.emit(_in_window_ref("c1"), run_id=ctx.run_id)
    d = CompensationDispatcher(mutation_store=store)

    def boom(_m):
        raise RuntimeError("psp down")

    out = d.issue_reversal(ctx, call_id="c1", reversal_executor=boom)
    assert out.kind == "failed"
    assert store.query(run_id=ctx.run_id)[0].state is MutationState.COMPENSATION_FAILED


def test_expired_window_refuses_reversal(ctx):
    store = MutationStore(":memory:")
    expired = MutationRef(
        original_call_id="c1",
        tool_id="pay.refund",
        reversal_class=ReversalClass.COMPENSABLE,
        idempotency_key="idem_k",
        reversal_expires_at="2000-01-01T00:00:00+00:00",
        state=MutationState.REVERSAL_AVAILABLE,
    )
    store.emit(expired, run_id=ctx.run_id)
    d = CompensationDispatcher(mutation_store=store)
    out = d.issue_reversal(ctx, call_id="c1", reversal_executor=lambda m: True)
    assert out.kind == "reversal_refused"


# ---------------------------------------------------------------------------
# Executor hook (observe-only)
# ---------------------------------------------------------------------------


class _StubLog:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def log_tool_call(self, **kw) -> None:
        self.calls.append(kw)


def _failing_registry():
    from brain.kernel.contracts import SafetyClass, ToolSpec
    from brain.kernel.tooling.registry import ToolRegistry

    reg = ToolRegistry()

    def boom(**_):
        raise RuntimeError("denied by policy")

    reg.register(
        ToolSpec(tool_id="do.thing", name="thing", safety_class=SafetyClass.NETWORK, max_retries=0),
        boom,
    )
    return reg


def test_executor_records_verdict_when_dispatcher_set():
    from brain.kernel.tooling.executor import ToolExecutor
    from brain.kernel.tooling.permissions import ToolPolicy

    log = _StubLog()
    ex = ToolExecutor(
        registry=_failing_registry(),
        policy=ToolPolicy.normal(),
        event_log=log,
        compensation_dispatcher=CompensationDispatcher(),
    )
    result = ex.execute(RunContext(session_id="s"), "do.thing", {})
    assert result.success is False
    md = log.calls[-1]["metadata"]
    assert md["failure_verdict"] == ErrorKind.POLICY_DENIED.value
    assert md["recommended_compensation"] == CompensationAction.ESCALATE_TO_HUMAN.value


def test_executor_without_dispatcher_records_no_verdict():
    from brain.kernel.tooling.executor import ToolExecutor
    from brain.kernel.tooling.permissions import ToolPolicy

    log = _StubLog()
    ex = ToolExecutor(registry=_failing_registry(), policy=ToolPolicy.normal(), event_log=log)
    ex.execute(RunContext(session_id="s"), "do.thing", {})
    md = log.calls[-1]["metadata"]
    assert "failure_verdict" not in md  # regression: byte-identical metadata


def test_reversal_is_idempotent_executor_runs_once(ctx):
    """Regression: a re-dispatched reversal must not run the executor twice."""
    store = MutationStore(":memory:")
    store.emit(_in_window_ref("c1"), run_id=ctx.run_id)
    d = CompensationDispatcher(mutation_store=store)
    calls: list[str] = []

    def runner(m):
        calls.append(m.mutation_id)
        return True

    o1 = d.issue_reversal(ctx, call_id="c1", reversal_executor=runner)
    o2 = d.issue_reversal(ctx, call_id="c1", reversal_executor=runner)
    assert o1.kind == "reversed"
    assert o2.kind == "reversed"  # idempotent success
    assert "idempotent no-op" in o2.detail
    assert len(calls) == 1  # executor invoked exactly once across both dispatches
    assert store.query(run_id=ctx.run_id)[0].state is MutationState.COMPENSATED


def test_reversal_is_concurrency_safe(ctx):
    """Regression: two concurrent issue_reversal() calls must run the executor once."""
    import threading

    store = MutationStore(":memory:")
    store.emit(_in_window_ref("c1"), run_id=ctx.run_id)
    d = CompensationDispatcher(mutation_store=store)

    calls: list[str] = []
    calls_lock = threading.Lock()
    start = threading.Barrier(2)
    results: list[str] = []
    results_lock = threading.Lock()

    def runner(m):
        with calls_lock:
            calls.append(m.mutation_id)
        return True

    def worker():
        start.wait()  # maximize the race window
        out = d.issue_reversal(ctx, call_id="c1", reversal_executor=runner)
        with results_lock:
            results.append(out.kind)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(calls) == 1  # executor invoked exactly once despite the race
    assert results.count("reversed") == 2  # both report idempotent success
    assert store.query(run_id=ctx.run_id)[0].state is MutationState.COMPENSATED


def test_concurrent_reversal_failure_reports_no_false_success(ctx):
    """Regression: when the winning reversal FAILS, a concurrent loser must not
    report success. Both must reflect the real (failed) outcome, executor once."""
    import threading

    store = MutationStore(":memory:")
    store.emit(_in_window_ref("c1"), run_id=ctx.run_id)
    d = CompensationDispatcher(mutation_store=store)

    calls: list[str] = []
    calls_lock = threading.Lock()
    start = threading.Barrier(2)
    results: list[str] = []
    results_lock = threading.Lock()

    def failing_runner(m):
        with calls_lock:
            calls.append(m.mutation_id)
        return False  # the reversal genuinely fails

    def worker():
        start.wait()
        out = d.issue_reversal(ctx, call_id="c1", reversal_executor=failing_runner)
        with results_lock:
            results.append(out.kind)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(calls) == 1  # executor invoked exactly once
    assert "reversed" not in results  # NO false success
    assert all(k == "failed" for k in results)  # both reflect the true outcome
    assert store.query(run_id=ctx.run_id)[0].state is MutationState.COMPENSATION_FAILED
