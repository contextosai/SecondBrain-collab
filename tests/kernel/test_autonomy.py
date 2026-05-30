"""Tests for Wave 5C — earned autonomy budget."""

from __future__ import annotations

import pytest

from brain.kernel.autonomy import (
    AutonomyCaps,
    AutonomyMode,
    AutonomySignals,
    AutonomyState,
    DegradeTrigger,
    compute_autonomy,
    degrade,
    reversibility_score,
)
from brain.kernel.contracts import ReversalClass


# ---------------------------------------------------------------------------
# Scoring → mode
# ---------------------------------------------------------------------------


def test_perfect_signals_earn_auto_execute():
    d = compute_autonomy(AutonomySignals(1, 1, 1, 1, 1, 0, 0))
    assert d.score == pytest.approx(0.90)
    assert d.mode is AutonomyMode.AUTO_EXECUTE
    assert d.capped_by == []


def test_zero_signals_floor_to_read():
    d = compute_autonomy(AutonomySignals())
    assert d.mode is AutonomyMode.READ


def test_negative_signals_spend_autonomy():
    base = AutonomySignals(0.9, 0.9, 0.9, 0.9, 0.9)
    risky = AutonomySignals(0.9, 0.9, 0.9, 0.9, 0.9, task_risk=1.0, user_impact=1.0)
    assert compute_autonomy(risky).mode < compute_autonomy(base).mode


def test_score_is_clamped_to_unit_interval():
    # huge risk can't drive the score below 0
    d = compute_autonomy(AutonomySignals(task_risk=1.0, user_impact=1.0))
    assert 0.0 <= d.score <= 1.0
    assert d.mode is AutonomyMode.READ


@pytest.mark.parametrize(
    "rc,expected",
    [
        (ReversalClass.REVERSIBLE, 1.0),
        (ReversalClass.COMPENSABLE, 0.5),
        (ReversalClass.IRREVERSIBLE, 0.0),
    ],
)
def test_reversibility_score(rc, expected):
    assert reversibility_score(rc) == expected


def test_reversibility_signal_changes_mode():
    reversible = AutonomySignals(0.8, 0.8, 0.8, 0.8, reversibility=1.0)
    irreversible = AutonomySignals(0.8, 0.8, 0.8, 0.8, reversibility=0.0)
    assert compute_autonomy(reversible).mode >= compute_autonomy(irreversible).mode


# ---------------------------------------------------------------------------
# Caps
# ---------------------------------------------------------------------------


def test_lowest_cap_wins_over_score():
    hi = AutonomySignals(1, 1, 1, 1, 1)
    d = compute_autonomy(hi, AutonomyCaps(policy_ceiling=AutonomyMode.DRAFT))
    assert d.mode is AutonomyMode.DRAFT
    assert d.capped_by == ["policy"]
    assert d.mode_from_score is AutonomyMode.AUTO_EXECUTE  # what it *would* have been


def test_multiple_caps_at_floor_all_named():
    hi = AutonomySignals(1, 1, 1, 1, 1)
    d = compute_autonomy(
        hi,
        AutonomyCaps(
            policy_ceiling=AutonomyMode.RECOMMEND,
            financial_ceiling=AutonomyMode.RECOMMEND,
        ),
    )
    assert d.mode is AutonomyMode.RECOMMEND
    assert d.capped_by == ["financial", "policy"]


def test_cap_above_earned_does_not_bind():
    mid = AutonomySignals(0.6, 0.6, 0.5, 0.5, 0.5)  # earns ~recommend/draft
    d = compute_autonomy(mid, AutonomyCaps(policy_ceiling=AutonomyMode.AUTO_EXECUTE))
    assert d.capped_by == []


# ---------------------------------------------------------------------------
# Degradation
# ---------------------------------------------------------------------------


def test_policy_violation_drops_one_rung():
    assert degrade(AutonomyMode.AUTO_EXECUTE, DegradeTrigger.POLICY_VIOLATION) is (
        AutonomyMode.EXECUTE_WITH_APPROVAL
    )


def test_safety_violation_floors_to_read():
    assert degrade(AutonomyMode.AUTO_EXECUTE, DegradeTrigger.SAFETY_VIOLATION) is AutonomyMode.READ


def test_degrade_never_below_read():
    assert degrade(AutonomyMode.READ, DegradeTrigger.POLICY_VIOLATION) is AutonomyMode.READ


# ---------------------------------------------------------------------------
# AutonomyState freeze semantics
# ---------------------------------------------------------------------------


def test_failed_replay_freezes_promotion():
    st = AutonomyState(mode=AutonomyMode.EXECUTE_WITH_APPROVAL).apply(DegradeTrigger.FAILED_REPLAY)
    assert st.frozen is True
    assert st.mode is AutonomyMode.DRAFT
    # a strong decision cannot raise the mode while frozen
    strong = compute_autonomy(AutonomySignals(1, 1, 1, 1, 1))
    assert st.reconsider(strong).mode is AutonomyMode.DRAFT


def test_unfreeze_allows_promotion():
    st = AutonomyState(mode=AutonomyMode.DRAFT, frozen=True)
    strong = compute_autonomy(AutonomySignals(1, 1, 1, 1, 1))
    assert st.unfreeze().reconsider(strong).mode is AutonomyMode.AUTO_EXECUTE


def test_reconsider_can_lower_even_while_frozen():
    st = AutonomyState(mode=AutonomyMode.AUTO_EXECUTE, frozen=True)
    weak = compute_autonomy(AutonomySignals())  # read
    assert st.reconsider(weak).mode is AutonomyMode.READ


def test_cost_spike_is_not_a_freeze():
    st = AutonomyState(mode=AutonomyMode.AUTO_EXECUTE).apply(DegradeTrigger.COST_SPIKE)
    assert st.frozen is False
    assert st.mode is AutonomyMode.EXECUTE_WITH_APPROVAL
