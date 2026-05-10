"""Tests for travel goal store and plan store."""

from __future__ import annotations

from brain.config import get_settings
from brain.state import EventLog, run_migrations
from brain.travel.goal_store import TravelGoalStore
from brain.travel.models import (
    TravelEvent,
    TravelGoal,
    TravelPlan,
    TravelPlanComponent,
    TravelPreference,
)
from brain.travel.plan_store import TravelPlanStore


def _init() -> tuple[TravelGoalStore, TravelPlanStore]:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    goal_store = TravelGoalStore(settings.paths.db_path, event_log=event_log)
    plan_store = TravelPlanStore(settings.paths.db_path, event_log=event_log)
    return goal_store, plan_store


# ── Goal CRUD ──────────────────────────────────────────────────────────


def test_goal_add_and_get():
    gs, _ = _init()
    goal = gs.add_goal(TravelGoal(goal_id="", destination="Goa", origin="DEL", budget_amount=50000))
    assert goal.goal_id.startswith("goal_")
    assert goal.destination == "Goa"

    fetched = gs.get_goal(goal.goal_id)
    assert fetched is not None
    assert fetched.goal_id == goal.goal_id


def test_goal_list():
    gs, _ = _init()
    gs.add_goal(TravelGoal(goal_id="", destination="Mumbai", origin="DEL"))
    goals = gs.list_goals()
    assert len(goals) >= 1
    dests = [g.destination for g in goals]
    assert "Mumbai" in dests


def test_goal_update_status():
    gs, _ = _init()
    goal = gs.add_goal(TravelGoal(goal_id="", destination="Jaipur", origin="DEL"))
    updated = gs.update_goal_status(goal.goal_id, "searching")
    assert updated.status == "searching"


def test_goal_list_with_status_filter():
    gs, _ = _init()
    goal = gs.add_goal(TravelGoal(goal_id="", destination="Kochi", origin="BLR"))
    gs.update_goal_status(goal.goal_id, "searching")
    searching = gs.list_goals(status="searching")
    ids = [g.goal_id for g in searching]
    assert goal.goal_id in ids


# ── Event CRUD ─────────────────────────────────────────────────────────


def test_event_append_and_list():
    gs, _ = _init()
    goal = gs.add_goal(TravelGoal(goal_id="", destination="Chennai", origin="DEL"))
    evt = gs.append_event(
        TravelEvent(
            event_id="",
            goal_id=goal.goal_id,
            event_type="test_event",
            payload={"msg": "hello"},
        )
    )
    assert evt.event_id.startswith("tevt_")

    events = gs.list_events(goal.goal_id)
    assert len(events) >= 1
    types = [e.event_type for e in events]
    assert "test_event" in types


def test_event_get():
    gs, _ = _init()
    goal = gs.add_goal(TravelGoal(goal_id="", destination="Hyderabad", origin="DEL"))
    evt = gs.append_event(
        TravelEvent(
            event_id="",
            goal_id=goal.goal_id,
            event_type="check",
        )
    )
    fetched = gs.get_event(evt.event_id)
    assert fetched is not None
    assert fetched.event_type == "check"


# ── Preference CRUD ────────────────────────────────────────────────────


def test_preference_upsert_and_get():
    gs, _ = _init()
    pref = gs.upsert_preference(
        TravelPreference(
            pref_id="",
            user_id="default",
            category="flight",
            key="seat_preference",
            value="window",
            confidence=0.8,
        )
    )
    assert pref.value == "window"

    fetched = gs.get_preference("default", "flight", "seat_preference")
    assert fetched is not None
    assert fetched.value == "window"


def test_preference_upsert_overwrites():
    gs, _ = _init()
    gs.upsert_preference(
        TravelPreference(
            pref_id="",
            user_id="default",
            category="hotel",
            key="min_stars",
            value="3",
        )
    )
    gs.upsert_preference(
        TravelPreference(
            pref_id="",
            user_id="default",
            category="hotel",
            key="min_stars",
            value="4",
        )
    )
    fetched = gs.get_preference("default", "hotel", "min_stars")
    assert fetched is not None
    assert fetched.value == "4"


def test_preference_list():
    gs, _ = _init()
    gs.upsert_preference(
        TravelPreference(
            pref_id="",
            user_id="default",
            category="dining",
            key="cuisine",
            value="indian",
        )
    )
    prefs = gs.list_preferences(category="dining")
    assert len(prefs) >= 1


# ── Plan CRUD ──────────────────────────────────────────────────────────


def test_plan_add_and_get():
    _, ps = _init()
    plan = ps.add(
        TravelPlan(
            plan_id="",
            goal_id="goal_test",
            total_cost=25000,
            components=[
                TravelPlanComponent(component_type="flight", provider="IndiGo", cost=5000),
                TravelPlanComponent(component_type="hotel", provider="Taj", cost=20000),
            ],
            scores={"total": 0.85},
        )
    )
    assert plan.plan_id.startswith("plan_")
    assert len(plan.components) == 2

    fetched = ps.get(plan.plan_id)
    assert fetched is not None
    assert fetched.total_cost == 25000


def test_plan_list_by_goal():
    _, ps = _init()
    ps.add(TravelPlan(plan_id="", goal_id="goal_list_test", total_cost=10000))
    ps.add(TravelPlan(plan_id="", goal_id="goal_list_test", total_cost=20000))
    plans = ps.list_by_goal("goal_list_test")
    assert len(plans) >= 2


def test_plan_update_status():
    _, ps = _init()
    plan = ps.add(TravelPlan(plan_id="", goal_id="goal_status", total_cost=15000))
    updated = ps.update_status(plan.plan_id, "simulated")
    assert updated.status == "simulated"


def test_plan_update_risks():
    _, ps = _init()
    plan = ps.add(TravelPlan(plan_id="", goal_id="goal_risks", total_cost=18000))
    updated = ps.update_risks(
        plan.plan_id, {"delay_prob": 0.15}, {"total": 0.8, "adjusted_total": 0.75}
    )
    assert updated.risks.get("delay_prob") == 0.15
    assert updated.scores.get("adjusted_total") == 0.75
