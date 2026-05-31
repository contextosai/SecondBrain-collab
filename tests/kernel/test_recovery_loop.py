"""Tests for Wave 5B-2 — the post-hoc Recovery Loop.

Guarantees:
  1. An AssumptionInvalidated event reaches the loop via the EventBus.
  2. Only in-window mutations whose assumption_refs contain the invalidated
     ref are recovered (everything else is a no-op).
  3. Approval-mode separation: AUTO auto-fires the guarded reversal;
     HUMAN / DUAL_CONTROL escalate and NEVER execute.
  4. Reversal still goes through the Track-B-1 token guard + state transitions,
     and a linked reversal/escalation DecisionRecord is emitted.
"""

from __future__ import annotations

import pytest

from brain.kernel.compensation import CompensationDispatcher
from brain.kernel.contracts import (
    MutationRef,
    MutationState,
    RecoveryApprovalMode,
    ReversalClass,
    ReversalSpec,
    SafetyClass,
    ToolSpec,
)
from brain.kernel.events import AssumptionInvalidated, EventBus
from brain.kernel.recovery_loop import (
    RecoveryLoop,
    registry_approval_resolver,
)
from brain.kernel.reversibility import MutationStore
from brain.kernel.tooling.registry import ToolRegistry


def _ref(call_id: str, assumptions: list[str], *, window: bool = True) -> MutationRef:
    return MutationRef(
        original_call_id=call_id,
        tool_id="pay.refund",
        reversal_class=ReversalClass.COMPENSABLE,
        idempotency_key=f"k_{call_id}",
        assumption_refs=assumptions,
        subject_ref="order_42",
        reversal_expires_at=(
            "2999-01-01T00:00:00+00:00" if window else "2000-01-01T00:00:00+00:00"
        ),
        state=MutationState.REVERSAL_AVAILABLE,
    )


class _CaptureStore:
    """Stand-in decision store that records emitted records."""

    def __init__(self) -> None:
        self.records: list = []

    def emit(self, record, **_kw) -> str:
        self.records.append(record)
        return record.record_id


def _loop(store, *, runner=None, resolver=None, decision_store=None) -> RecoveryLoop:
    kwargs = {}
    if resolver is not None:
        kwargs["approval_resolver"] = resolver
    return RecoveryLoop(
        mutation_store=store,
        dispatcher=CompensationDispatcher(mutation_store=store),
        reversal_runner=runner,
        decision_store=decision_store,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# AUTO mode — auto-fire the guarded reversal
# ---------------------------------------------------------------------------


def test_auto_mode_reverses_and_transitions_and_records():
    store = MutationStore(":memory:")
    store.emit(_ref("c1", ["order_not_shipped"]), run_id="run_x")
    ds = _CaptureStore()
    ran: list[str] = []
    loop = _loop(
        store,
        runner=lambda m: ran.append(m.mutation_id) or True,
        resolver=lambda m: RecoveryApprovalMode.AUTO,
        decision_store=ds,
    )

    outs = loop.handle(run_id="run_x", assumption_ref="order_not_shipped", reason="shipped")

    assert len(outs) == 1
    assert outs[0].disposition == "reversed"
    assert ran == [outs[0].mutation_id]
    assert store.query(run_id="run_x")[0].state is MutationState.COMPENSATED
    # linked reversal decision
    rec = ds.records[-1]
    assert rec.decision_key == "kernel.recovery.reversal"
    assert rec.reverses_mutation_ref == outs[0].mutation_id
    assert rec.assumption_refs == ["order_not_shipped"]
    assert rec.reverses_call_id == "c1"


def test_auto_mode_without_runner_escalates():
    store = MutationStore(":memory:")
    store.emit(_ref("c1", ["a"]), run_id="run_x")
    loop = _loop(store, runner=None, resolver=lambda m: RecoveryApprovalMode.AUTO)
    outs = loop.handle(run_id="run_x", assumption_ref="a")
    assert outs[0].disposition == "escalated"
    # not executed → still available
    assert store.query(run_id="run_x")[0].state is MutationState.REVERSAL_AVAILABLE


def test_auto_mode_reversal_failure_marks_compensation_failed():
    store = MutationStore(":memory:")
    store.emit(_ref("c1", ["a"]), run_id="run_x")
    loop = _loop(store, runner=lambda m: False, resolver=lambda m: RecoveryApprovalMode.AUTO)
    outs = loop.handle(run_id="run_x", assumption_ref="a")
    assert outs[0].disposition == "failed"
    assert store.query(run_id="run_x")[0].state is MutationState.COMPENSATION_FAILED


# ---------------------------------------------------------------------------
# Approval-mode separation — HUMAN / DUAL_CONTROL never auto-execute
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [RecoveryApprovalMode.HUMAN, RecoveryApprovalMode.DUAL_CONTROL])
def test_non_auto_modes_escalate_without_executing(mode):
    store = MutationStore(":memory:")
    store.emit(_ref("c1", ["a"]), run_id="run_x")
    ds = _CaptureStore()
    ran: list[int] = []
    loop = _loop(
        store,
        runner=lambda m: ran.append(1) or True,
        resolver=lambda m: mode,
        decision_store=ds,
    )

    outs = loop.handle(run_id="run_x", assumption_ref="a")

    assert outs[0].disposition == "escalated"
    assert ran == []  # runner must NOT be called
    assert store.query(run_id="run_x")[0].state is MutationState.REVERSAL_AVAILABLE
    assert ds.records[-1].decision_key == "kernel.recovery.escalation"


def test_default_resolver_escalates():
    """No resolver wired ⇒ default HUMAN ⇒ escalate (safe by default)."""
    store = MutationStore(":memory:")
    store.emit(_ref("c1", ["a"]), run_id="run_x")
    ran: list[int] = []
    loop = _loop(store, runner=lambda m: ran.append(1) or True)  # no resolver
    outs = loop.handle(run_id="run_x", assumption_ref="a")
    assert outs[0].disposition == "escalated"
    assert ran == []


# ---------------------------------------------------------------------------
# Matching / scoping
# ---------------------------------------------------------------------------


def test_unrelated_assumption_is_noop():
    store = MutationStore(":memory:")
    store.emit(_ref("c1", ["order_not_shipped"]), run_id="run_x")
    loop = _loop(store, runner=lambda m: True, resolver=lambda m: RecoveryApprovalMode.AUTO)
    assert loop.handle(run_id="run_x", assumption_ref="nonexistent") == []


def test_expired_window_is_not_matched():
    store = MutationStore(":memory:")
    store.emit(_ref("c1", ["a"], window=False), run_id="run_x")
    loop = _loop(store, runner=lambda m: True, resolver=lambda m: RecoveryApprovalMode.AUTO)
    assert loop.handle(run_id="run_x", assumption_ref="a") == []


def test_other_run_not_matched():
    store = MutationStore(":memory:")
    store.emit(_ref("c1", ["a"]), run_id="run_x")
    loop = _loop(store, runner=lambda m: True, resolver=lambda m: RecoveryApprovalMode.AUTO)
    assert loop.handle(run_id="other_run", assumption_ref="a") == []


def test_multiple_affected_mutations_all_recovered():
    store = MutationStore(":memory:")
    store.emit(_ref("c1", ["a"]), run_id="run_x")
    store.emit(_ref("c2", ["a", "b"]), run_id="run_x")
    store.emit(_ref("c3", ["b"]), run_id="run_x")  # not affected by "a"
    loop = _loop(store, runner=lambda m: True, resolver=lambda m: RecoveryApprovalMode.AUTO)
    outs = loop.handle(run_id="run_x", assumption_ref="a")
    assert {o.disposition for o in outs} == {"reversed"}
    assert len(outs) == 2


# ---------------------------------------------------------------------------
# EventBus wiring
# ---------------------------------------------------------------------------


def test_subscribe_drives_handle_on_emit():
    store = MutationStore(":memory:")
    store.emit(_ref("c1", ["weather_clear"]), run_id="run_z")
    fired: list[str] = []
    loop = _loop(
        store,
        runner=lambda m: fired.append(m.mutation_id) or True,
        resolver=lambda m: RecoveryApprovalMode.AUTO,
    )
    bus = EventBus()
    loop.subscribe(bus)

    bus.emit(AssumptionInvalidated(run_id="run_z", assumption_ref="weather_clear"))

    assert len(fired) == 1
    assert store.query(run_id="run_z")[0].state is MutationState.COMPENSATED


def test_subscribe_ignores_other_events():
    store = MutationStore(":memory:")
    store.emit(_ref("c1", ["a"]), run_id="run_z")
    fired: list[int] = []
    loop = _loop(
        store,
        runner=lambda m: fired.append(1) or True,
        resolver=lambda m: RecoveryApprovalMode.AUTO,
    )
    bus = EventBus()
    loop.subscribe(bus)
    from brain.kernel.events import ToolReturned

    bus.emit(ToolReturned(run_id="run_z", tool_name="x", success=False))
    assert fired == []


# ---------------------------------------------------------------------------
# registry_approval_resolver
# ---------------------------------------------------------------------------


def test_registry_resolver_reads_spec_mode():
    reg = ToolRegistry()
    reg.register(
        ToolSpec(
            tool_id="pay.refund",
            name="refund",
            safety_class=SafetyClass.NETWORK,
            reversal=ReversalSpec(
                reversal_class=ReversalClass.COMPENSABLE,
                recovery_approval_mode=RecoveryApprovalMode.AUTO,
            ),
        ),
        lambda **_: {},
    )
    resolver = registry_approval_resolver(reg)
    assert resolver(_ref("c1", ["a"])) is RecoveryApprovalMode.AUTO


def test_registry_resolver_unknown_tool_defaults_human():
    resolver = registry_approval_resolver(ToolRegistry())
    assert resolver(_ref("c1", ["a"])) is RecoveryApprovalMode.HUMAN


def test_dispatcher_escalated_maps_to_escalation_not_failed():
    """Regression: a dispatcher 'escalated' outcome (e.g. concurrent reversal
    still in flight) must record an escalation, not a failed reversal."""
    from brain.kernel.compensation import CompensationAction, DispatchOutcome
    from brain.kernel.error_classifier import ErrorKind

    class _StubDispatcher:
        def issue_reversal(self, ctx, *, call_id, reversal_executor):
            return DispatchOutcome(
                kind="escalated",
                verdict=ErrorKind.UNKNOWN,
                action=CompensationAction.ISSUE_REVERSAL,
                mutation_id="m",
                detail="concurrent reversal still in flight",
            )

    store = MutationStore(":memory:")
    store.emit(_ref("c1", ["a"]), run_id="run_x")
    ds = _CaptureStore()
    loop = RecoveryLoop(
        mutation_store=store,
        dispatcher=_StubDispatcher(),
        reversal_runner=lambda m: True,
        approval_resolver=lambda m: RecoveryApprovalMode.AUTO,
        decision_store=ds,
    )
    outs = loop.handle(run_id="run_x", assumption_ref="a")
    assert outs[0].disposition == "escalated"
    assert ds.records[-1].decision_key == "kernel.recovery.escalation"
