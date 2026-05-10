"""Tests for the travel goal state machine and manager."""

from __future__ import annotations

import pytest

from brain.config import get_settings
from brain.state import EventLog, run_migrations
from brain.travel.goal_manager import GoalStateMachine, TravelGoalManager


def _init() -> TravelGoalManager:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    return TravelGoalManager(settings.paths.db_path, event_log=event_log)


# ── State Machine ──────────────────────────────────────────────────────


def test_valid_transitions():
    assert GoalStateMachine.can_transition("planning", "searching") is True
    assert GoalStateMachine.can_transition("searching", "optimizing") is True
    assert GoalStateMachine.can_transition("optimizing", "confirming") is True
    assert GoalStateMachine.can_transition("confirming", "booked") is True
    assert GoalStateMachine.can_transition("booked", "monitoring") is True
    assert GoalStateMachine.can_transition("monitoring", "completed") is True


def test_cancel_from_any_non_terminal():
    for state in ["planning", "searching", "optimizing", "confirming", "booked", "monitoring"]:
        assert GoalStateMachine.can_transition(state, "cancelled") is True


def test_invalid_transitions():
    assert GoalStateMachine.can_transition("planning", "booked") is False
    assert GoalStateMachine.can_transition("completed", "planning") is False
    assert GoalStateMachine.can_transition("cancelled", "planning") is False


def test_validate_raises_on_invalid():
    with pytest.raises(ValueError, match="Invalid transition"):
        GoalStateMachine.validate_transition("planning", "booked")


# ── Goal Manager ───────────────────────────────────────────────────────


def test_create_goal():
    mgr = _init()
    goal = mgr.create_goal(
        destination="Goa",
        origin="DEL",
        date_start="2026-12-20",
        date_end="2026-12-25",
        budget_amount=50000,
    )
    assert goal.status == "planning"
    assert goal.destination == "Goa"
    assert goal.goal_id.startswith("goal_")


def test_transition():
    mgr = _init()
    goal = mgr.create_goal(destination="Mumbai", origin="DEL")
    updated = mgr.transition(goal.goal_id, "searching")
    assert updated.status == "searching"


def test_transition_invalid():
    mgr = _init()
    goal = mgr.create_goal(destination="Jaipur", origin="DEL")
    with pytest.raises(ValueError, match="Invalid transition"):
        mgr.transition(goal.goal_id, "booked")


def test_get_active_goals():
    mgr = _init()
    g1 = mgr.create_goal(destination="ActiveTest1", origin="DEL")
    g2 = mgr.create_goal(destination="ActiveTest2", origin="DEL")
    mgr.transition(g2.goal_id, "cancelled")

    active = mgr.get_active_goals()
    active_ids = [g.goal_id for g in active]
    assert g1.goal_id in active_ids
    assert g2.goal_id not in active_ids


def test_events_logged_on_create_and_transition():
    mgr = _init()
    goal = mgr.create_goal(destination="EventTest", origin="DEL")
    mgr.transition(goal.goal_id, "searching")
    events = mgr.get_events(goal.goal_id)
    types = [e.event_type for e in events]
    assert "goal_created" in types
    assert "status_changed" in types


def test_extract_preferences():
    mgr = _init()
    goal = mgr.create_goal(
        destination="PrefTest",
        origin="DEL",
        preferences={"seat": "window", "meal": "veg"},
    )
    prefs = mgr.extract_preferences_from_goal(goal.goal_id)
    assert len(prefs) == 2
    keys = [p.key for p in prefs]
    assert "seat" in keys
    assert "meal" in keys
