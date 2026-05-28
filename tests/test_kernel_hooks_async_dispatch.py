"""Wave 3C: async dispatch semantics for the event-hook taxonomy.

Covers:

* parallel fan-out via :func:`asyncio.gather`
* per-hook :func:`asyncio.wait_for` timeout
* exception isolation: one hook raising doesn't stop the others
* timeout / exception → :data:`HookResult.FAILED_CONTINUE`
* :data:`HookResult.FAILED_ABORT` propagates to caller via
  :attr:`HookOutcome.should_abort` and the :func:`should_abort`
  helper, *without* aborting in-flight hooks (it's a signal, not
  cancellation)
* back-compat: hooks returning ``None`` coerce to CONTINUE
* HookOutcome carries ``elapsed_s`` populated from the run's
  wall-clock
"""

from __future__ import annotations

import asyncio
import time

import pytest

from brain.kernel.hook_registry import (
    HookRegistry,
    should_abort,
)
from brain.kernel.hooks import (
    HookEvent,
    HookOutcome,
    HookResult,
    SessionStartPayload,
    StopPayload,
)


def _payload(event: HookEvent = HookEvent.SESSION_START) -> SessionStartPayload:
    return SessionStartPayload(event=event, run_id="r1", agent_name="a1")


@pytest.fixture
def registry() -> HookRegistry:
    # install_defaults=False — we want a clean registry for event tests
    return HookRegistry(install_defaults=False)


# ---------------------------------------------------------------------------
# Registration mechanics
# ---------------------------------------------------------------------------


def test_register_event_rejects_non_hookevent(registry):
    with pytest.raises(TypeError):
        registry.register_event("session_start", lambda p: None)  # type: ignore[arg-type]


def test_register_event_rejects_non_callable(registry):
    with pytest.raises(TypeError):
        registry.register_event(HookEvent.SESSION_START, 123)  # type: ignore[arg-type]


def test_register_event_sorts_by_priority(registry):
    a = lambda p: None  # noqa: E731
    b = lambda p: None  # noqa: E731
    c = lambda p: None  # noqa: E731
    registry.register_event(HookEvent.SESSION_START, b, priority=10)
    registry.register_event(HookEvent.SESSION_START, a, priority=1)
    registry.register_event(HookEvent.SESSION_START, c, priority=5)
    ordered = registry.event_hooks_for(HookEvent.SESSION_START)
    assert ordered == [a, c, b]


def test_unregister_event_removes_specific_hook(registry):
    a = lambda p: None  # noqa: E731
    b = lambda p: None  # noqa: E731
    registry.register_event(HookEvent.SESSION_START, a)
    registry.register_event(HookEvent.SESSION_START, b)
    assert registry.unregister_event(HookEvent.SESSION_START, a) is True
    assert registry.event_hooks_for(HookEvent.SESSION_START) == [b]
    # Idempotent: second unregister is a no-op.
    assert registry.unregister_event(HookEvent.SESSION_START, a) is False


def test_list_event_hooks_includes_event_priority_name(registry):
    async def h(p):
        return None

    registry.register_event(HookEvent.STOP, h, priority=42, name="my_hook")
    rows = registry.list_event_hooks()
    assert len(rows) == 1
    row = rows[0]
    assert row["event"] == "stop"
    assert row["priority"] == 42
    assert row["hook_name"] == "my_hook"


# ---------------------------------------------------------------------------
# Dispatch mechanics
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dispatch_with_no_hooks_returns_empty(registry):
    outcomes = await registry.dispatch(HookEvent.SESSION_START, _payload())
    assert outcomes == []


@pytest.mark.asyncio
async def test_dispatch_rejects_wrong_payload_type(registry):
    # PreCompactPayload's event differs from SESSION_START — but
    # dispatch only validates payload is a HookPayloadBase subclass,
    # not that payload.event matches. So feed a non-base value.
    with pytest.raises(TypeError):
        await registry.dispatch(HookEvent.SESSION_START, "not a payload")  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_two_async_hooks_fire_in_parallel(registry):
    """Total wall time ≈ slowest hook (not sum) when fired in parallel."""

    async def slow_hook(payload):
        await asyncio.sleep(0.15)
        return HookResult.CONTINUE

    async def also_slow_hook(payload):
        await asyncio.sleep(0.15)
        return HookResult.CONTINUE

    registry.register_event(HookEvent.SESSION_START, slow_hook)
    registry.register_event(HookEvent.SESSION_START, also_slow_hook)
    started = time.monotonic()
    outcomes = await registry.dispatch(HookEvent.SESSION_START, _payload(), timeout_s=2.0)
    elapsed = time.monotonic() - started
    assert len(outcomes) == 2
    # Parallel: total ≈ 0.15s, NOT 0.3s. Give generous slack for CI.
    assert elapsed < 0.28, f"hooks fired sequentially (took {elapsed:.3f}s)"
    assert all(o.result is HookResult.CONTINUE for o in outcomes)


@pytest.mark.asyncio
async def test_sync_hook_is_offloaded_via_to_thread(registry):
    """Sync hooks must not block the event loop while they run."""
    flag = {"called": False}

    def sync_hook(payload):
        time.sleep(0.05)
        flag["called"] = True
        return None

    registry.register_event(HookEvent.SESSION_START, sync_hook)
    outcomes = await registry.dispatch(HookEvent.SESSION_START, _payload())
    assert len(outcomes) == 1
    assert outcomes[0].result is HookResult.CONTINUE
    assert flag["called"] is True


@pytest.mark.asyncio
async def test_hung_hook_times_out_to_failed_continue(registry):
    async def hung_hook(payload):
        await asyncio.sleep(10.0)
        return HookResult.CONTINUE  # never reached

    async def fast_hook(payload):
        return HookResult.CONTINUE

    registry.register_event(HookEvent.SESSION_START, hung_hook)
    registry.register_event(HookEvent.SESSION_START, fast_hook)
    outcomes = await registry.dispatch(HookEvent.SESSION_START, _payload(), timeout_s=0.05)
    assert len(outcomes) == 2
    # By registration order: hung first, fast second.
    assert outcomes[0].result is HookResult.FAILED_CONTINUE
    assert outcomes[0].error and "timeout" in outcomes[0].error.lower()
    assert outcomes[1].result is HookResult.CONTINUE


@pytest.mark.asyncio
async def test_raising_hook_yields_failed_continue_and_other_hooks_still_run(registry):
    async def broken_hook(payload):
        raise RuntimeError("kaboom")

    async def good_hook(payload):
        return HookResult.CONTINUE

    registry.register_event(HookEvent.SESSION_START, broken_hook)
    registry.register_event(HookEvent.SESSION_START, good_hook)
    outcomes = await registry.dispatch(HookEvent.SESSION_START, _payload())
    assert len(outcomes) == 2
    assert outcomes[0].result is HookResult.FAILED_CONTINUE
    assert outcomes[0].error and "RuntimeError" in outcomes[0].error
    assert outcomes[1].result is HookResult.CONTINUE
    # other hooks ran in parallel — overall NOT marked as abort
    assert should_abort(outcomes) is False


@pytest.mark.asyncio
async def test_failed_abort_signals_caller_via_should_abort(registry):
    """The simulated caller observes the abort signal in the outcomes list."""

    async def aborting_hook(payload):
        return HookResult.FAILED_ABORT

    async def continuing_hook(payload):
        return HookResult.CONTINUE

    registry.register_event(HookEvent.PRE_COMPACT, aborting_hook)
    registry.register_event(HookEvent.PRE_COMPACT, continuing_hook)

    from brain.kernel.hooks import PreCompactPayload

    payload = PreCompactPayload(
        event=HookEvent.PRE_COMPACT,
        run_id="r",
        agent_name="a",
        seq_start=1,
        seq_end=2,
        tokens_before=100,
    )

    # Simulate the caller pattern: dispatch, then branch on should_abort.
    outcomes = await registry.dispatch(HookEvent.PRE_COMPACT, payload)
    abort_observed = should_abort(outcomes)
    assert abort_observed is True
    # The other hook still ran — abort is a signal, not cancellation.
    assert outcomes[1].result is HookResult.CONTINUE

    aborted_branch_taken = False
    if abort_observed:
        aborted_branch_taken = True
    assert aborted_branch_taken


@pytest.mark.asyncio
async def test_back_compat_none_return_coerces_to_continue(registry):
    """A legacy hook that returns nothing is treated as CONTINUE."""

    async def legacy_async_hook(payload):
        return None  # legacy hook semantics

    def legacy_sync_hook(payload):
        return None  # legacy sync hook

    registry.register_event(HookEvent.SESSION_START, legacy_async_hook)
    registry.register_event(HookEvent.SESSION_START, legacy_sync_hook)
    outcomes = await registry.dispatch(HookEvent.SESSION_START, _payload())
    assert [o.result for o in outcomes] == [HookResult.CONTINUE, HookResult.CONTINUE]


@pytest.mark.asyncio
async def test_hook_outcome_carries_elapsed_s(registry):
    """elapsed_s reflects real wall-clock spent in the hook."""

    async def slow_hook(payload):
        await asyncio.sleep(0.05)
        return HookResult.CONTINUE

    registry.register_event(HookEvent.STOP, slow_hook)
    payload = StopPayload(event=HookEvent.STOP, run_id="r", agent_name="a")
    outcomes = await registry.dispatch(HookEvent.STOP, payload, timeout_s=1.0)
    assert len(outcomes) == 1
    # >= 0.04s (sleep was 0.05s; small fudge for scheduler jitter)
    assert outcomes[0].elapsed_s >= 0.04
    assert outcomes[0].elapsed_s < 0.5  # but not absurdly large


@pytest.mark.asyncio
async def test_hook_returning_hook_outcome_directly_passes_through(registry):
    """Hooks can return a fully-constructed HookOutcome."""

    async def metadata_hook(payload):
        return HookOutcome(
            result=HookResult.CONTINUE,
            metadata={"k": "v"},
        )

    registry.register_event(HookEvent.SESSION_START, metadata_hook)
    outcomes = await registry.dispatch(HookEvent.SESSION_START, _payload())
    assert outcomes[0].result is HookResult.CONTINUE
    assert outcomes[0].metadata == {"k": "v"}
    # elapsed_s was 0.0 on the way in → coerce filled it from dispatcher timing.
    assert outcomes[0].elapsed_s > 0.0


@pytest.mark.asyncio
async def test_dispatch_outcomes_in_registration_order_not_completion_order(registry):
    """Even when fast hooks finish first, the outcomes list mirrors registration."""

    async def first_slow(payload):
        await asyncio.sleep(0.10)
        return HookOutcome(result=HookResult.CONTINUE, metadata={"id": "first"})

    async def second_fast(payload):
        return HookOutcome(result=HookResult.CONTINUE, metadata={"id": "second"})

    registry.register_event(HookEvent.SESSION_START, first_slow)
    registry.register_event(HookEvent.SESSION_START, second_fast)
    outcomes = await registry.dispatch(HookEvent.SESSION_START, _payload(), timeout_s=1.0)
    assert outcomes[0].metadata["id"] == "first"
    assert outcomes[1].metadata["id"] == "second"


@pytest.mark.asyncio
async def test_multiple_events_isolated(registry):
    """Hooks registered against event A don't fire for event B."""
    a_fired = []
    b_fired = []

    async def a_hook(payload):
        a_fired.append(payload)
        return HookResult.CONTINUE

    async def b_hook(payload):
        b_fired.append(payload)
        return HookResult.CONTINUE

    registry.register_event(HookEvent.SESSION_START, a_hook)
    registry.register_event(HookEvent.STOP, b_hook)

    await registry.dispatch(HookEvent.SESSION_START, _payload())
    assert len(a_fired) == 1
    assert len(b_fired) == 0

    stop_payload = StopPayload(event=HookEvent.STOP, run_id="r", agent_name="a")
    await registry.dispatch(HookEvent.STOP, stop_payload)
    assert len(a_fired) == 1
    assert len(b_fired) == 1


@pytest.mark.asyncio
async def test_should_abort_helper_empty_and_mixed(registry):
    """Helper API for callers that want to branch on abort without
    walking outcomes manually."""
    assert should_abort([]) is False
    assert (
        should_abort(
            [
                HookOutcome(result=HookResult.CONTINUE),
                HookOutcome(result=HookResult.FAILED_CONTINUE),
            ]
        )
        is False
    )
    assert (
        should_abort(
            [
                HookOutcome(result=HookResult.CONTINUE),
                HookOutcome(result=HookResult.FAILED_ABORT),
                HookOutcome(result=HookResult.CONTINUE),
            ]
        )
        is True
    )


@pytest.mark.asyncio
async def test_timeout_zero_or_negative_disables_wait_for(registry):
    """timeout_s<=0 disables the per-hook timeout — useful for one-shot
    callers that want to inherit the surrounding task cancellation only."""
    seen = []

    async def hook(payload):
        await asyncio.sleep(0.02)
        seen.append("ran")
        return HookResult.CONTINUE

    registry.register_event(HookEvent.SESSION_START, hook)
    outcomes = await registry.dispatch(HookEvent.SESSION_START, _payload(), timeout_s=0.0)
    assert len(outcomes) == 1
    assert outcomes[0].result is HookResult.CONTINUE
    assert seen == ["ran"]
