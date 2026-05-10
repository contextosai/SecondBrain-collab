"""Tests for the travel agent tools (ToolSpec functions)."""

from __future__ import annotations

from types import SimpleNamespace

from brain.config import get_settings
from brain.state import EventLog, run_migrations


def _make_mock_registry():
    """Create a minimal mock registry with settings and event_log."""
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    return SimpleNamespace(settings=settings, event_log=event_log)


# ── Goal creation ──────────────────────────────────────────────────────


def test_create_goal():
    from brain.agent.toolsets.travel import _create_goal

    registry = _make_mock_registry()
    result = _create_goal(
        registry,
        {
            "destination": "Goa",
            "origin": "DEL",
            "date_start": "2026-12-20",
            "date_end": "2026-12-25",
            "budget_amount": 50000,
        },
    )
    assert result["status"] == "created"
    assert result["goal"]["destination"] == "Goa"
    assert result["goal"]["goal_id"].startswith("goal_")


def test_create_goal_with_preferences():
    from brain.agent.toolsets.travel import _create_goal

    registry = _make_mock_registry()
    result = _create_goal(
        registry,
        {
            "destination": "Mumbai",
            "preferences": {"direct_flights_only": True, "min_hotel_stars": 4},
        },
    )
    assert result["status"] == "created"
    assert result["goal"]["preferences"]["direct_flights_only"] is True


def test_create_goal_persists_provenance_metadata():
    from brain.agent.toolsets.travel import _create_goal, _get_goal, _list_goals

    registry = _make_mock_registry()
    result = _create_goal(
        registry,
        {
            "destination": "Goa",
            "origin": "DEL",
            "metadata": {
                "session_id": "chat_meta_test",
                "provider": "openai",
                "model": "gpt-5-mini",
            },
        },
    )
    goal_id = result["goal"]["goal_id"]

    goal_result = _get_goal(registry, {"goal_id": goal_id})
    assert goal_result["goal"]["metadata"]["provider"] == "openai"
    assert goal_result["goal"]["metadata"]["model"] == "gpt-5-mini"

    list_result = _list_goals(registry, {})
    rows = [g for g in list_result["goals"] if g["goal_id"] == goal_id]
    assert rows
    assert rows[0]["metadata"]["session_id"] == "chat_meta_test"


# ── Plan generation ────────────────────────────────────────────────────


def test_generate_plans():
    from brain.agent.toolsets.travel import _create_goal, _generate_plans

    registry = _make_mock_registry()
    goal_result = _create_goal(
        registry,
        {
            "destination": "Goa",
            "origin": "DEL",
            "date_start": "2026-12-20",
            "date_end": "2026-12-25",
            "budget_amount": 50000,
        },
    )
    goal_id = goal_result["goal"]["goal_id"]

    result = _generate_plans(registry, {"goal_id": goal_id})
    assert result["status"] == "plans_generated"
    assert result["plan_count"] > 0
    assert len(result["plans"]) > 0
    assert result["plans"][0]["plan_id"].startswith("plan_")


def test_generate_plans_nonexistent_goal():
    from brain.agent.toolsets.travel import _generate_plans

    registry = _make_mock_registry()
    result = _generate_plans(registry, {"goal_id": "goal_doesnotexist"})
    assert "error" in result


# ── Simulation ─────────────────────────────────────────────────────────


def test_simulate():
    from brain.agent.toolsets.travel import _create_goal, _generate_plans, _simulate

    registry = _make_mock_registry()
    goal_result = _create_goal(
        registry,
        {
            "destination": "Goa",
            "origin": "DEL",
            "date_start": "2026-12-20",
            "date_end": "2026-12-25",
            "budget_amount": 80000,
        },
    )
    goal_id = goal_result["goal"]["goal_id"]
    _generate_plans(registry, {"goal_id": goal_id})

    result = _simulate(registry, {"goal_id": goal_id, "num_simulations": 30})
    assert result["status"] == "simulated"
    assert len(result["results"]) > 0
    assert "delay_probability" in result["results"][0]


# ── Recommendation ─────────────────────────────────────────────────────


def test_recommend():
    from brain.agent.toolsets.travel import _create_goal, _generate_plans, _simulate, _recommend

    registry = _make_mock_registry()
    goal_result = _create_goal(
        registry,
        {
            "destination": "Goa",
            "origin": "DEL",
            "date_start": "2026-12-20",
            "date_end": "2026-12-25",
            "budget_amount": 80000,
        },
    )
    goal_id = goal_result["goal"]["goal_id"]
    _generate_plans(registry, {"goal_id": goal_id})
    _simulate(registry, {"goal_id": goal_id, "num_simulations": 30})

    result = _recommend(registry, {"goal_id": goal_id})
    assert result["status"] == "recommended"
    assert result["recommended_plan"]["status"] == "recommended"


# ── Booking ────────────────────────────────────────────────────────────


def test_book():
    from brain.agent.toolsets.travel import (
        _create_goal,
        _generate_plans,
        _simulate,
        _recommend,
        _book,
    )

    registry = _make_mock_registry()
    goal_result = _create_goal(
        registry,
        {
            "destination": "Goa",
            "origin": "DEL",
            "date_start": "2026-12-20",
            "date_end": "2026-12-25",
            "budget_amount": 80000,
        },
    )
    goal_id = goal_result["goal"]["goal_id"]
    _generate_plans(registry, {"goal_id": goal_id})
    _simulate(registry, {"goal_id": goal_id, "num_simulations": 30})
    rec = _recommend(registry, {"goal_id": goal_id})
    plan_id = rec["recommended_plan"]["plan_id"]

    result = _book(registry, {"goal_id": goal_id, "plan_id": plan_id, "confirm": True})
    assert result["status"] == "booked"
    assert result["plan_id"] == plan_id
    assert result["gateway_decision"]["tier"] == "high_risk_mutation"


def test_book_requires_confirmation():
    from brain.agent.toolsets.travel import (
        _create_goal,
        _generate_plans,
        _simulate,
        _recommend,
        _book,
    )

    registry = _make_mock_registry()
    goal_result = _create_goal(
        registry,
        {
            "destination": "Goa",
            "origin": "DEL",
            "date_start": "2026-12-20",
            "date_end": "2026-12-25",
            "budget_amount": 80000,
        },
    )
    goal_id = goal_result["goal"]["goal_id"]
    _generate_plans(registry, {"goal_id": goal_id})
    _simulate(registry, {"goal_id": goal_id, "num_simulations": 30})
    rec = _recommend(registry, {"goal_id": goal_id})
    plan_id = rec["recommended_plan"]["plan_id"]

    result = _book(registry, {"goal_id": goal_id, "plan_id": plan_id})
    assert result["status"] == "confirm_required"
    assert result["gateway_decision"]["requires_confirmation"] is True


# ── List goals ─────────────────────────────────────────────────────────


def test_list_goals():
    from brain.agent.toolsets.travel import _create_goal, _list_goals

    registry = _make_mock_registry()
    _create_goal(registry, {"destination": "ListTest"})

    result = _list_goals(registry, {})
    assert result["goal_count"] >= 1
    dests = [g["destination"] for g in result["goals"]]
    assert "ListTest" in dests


def test_list_intents():
    from brain.agent.toolsets.travel import _list_intents

    registry = _make_mock_registry()
    result = _list_intents(registry, {})
    assert result["intent_count"] >= 10
    assert any(item["intent_id"] == "trip_plan" for item in result["intents"])


def test_list_decisions_after_answer():
    from brain.agent.toolsets.travel import _answer_query, _list_decisions

    registry = _make_mock_registry()
    _answer_query(
        registry,
        {
            "query": "best hotels midway between Gurgaon and Dharamshala",
            "date_start": "2026-12-20",
            "date_end": "2026-12-21",
            "max_results": 3,
        },
    )
    result = _list_decisions(registry, {"limit": 20})
    assert result["decision_count"] >= 1


# ── Get goal ───────────────────────────────────────────────────────────


def test_get_goal():
    from brain.agent.toolsets.travel import _create_goal, _get_goal

    registry = _make_mock_registry()
    cr = _create_goal(registry, {"destination": "GetTest"})
    goal_id = cr["goal"]["goal_id"]

    result = _get_goal(registry, {"goal_id": goal_id})
    assert result["goal"]["goal_id"] == goal_id
    assert len(result["events"]) >= 1


# ── Monitor ────────────────────────────────────────────────────────────


def test_monitor():
    from brain.agent.toolsets.travel import _monitor

    registry = _make_mock_registry()
    result = _monitor(registry, {})
    assert "alert_count" in result
    assert isinstance(result["alerts"], list)


# ── Preferences ────────────────────────────────────────────────────────


def test_list_preferences():
    from brain.agent.toolsets.travel import _list_preferences

    registry = _make_mock_registry()
    result = _list_preferences(registry, {})
    assert "preference_count" in result


# ── Knowledge Graph ────────────────────────────────────────────────────


def test_kg_seed():
    from brain.agent.toolsets.travel import _kg_seed

    registry = _make_mock_registry()
    result = _kg_seed(registry, {})
    assert result["status"] == "seeded"
    assert result["airports"] >= 9


def test_kg_query_route():
    from brain.agent.toolsets.travel import _kg_seed, _kg_query

    registry = _make_mock_registry()
    _kg_seed(registry, {})

    result = _kg_query(registry, {"query": "route:DEL:GOI"})
    assert result["route_count"] >= 1


def test_kg_query_airports():
    from brain.agent.toolsets.travel import _kg_seed, _kg_query

    registry = _make_mock_registry()
    _kg_seed(registry, {})

    result = _kg_query(registry, {"query": "type:travel_airport"})
    assert result["result_count"] >= 9


# ── Midway stays ───────────────────────────────────────────────────────


def test_midway_stays():
    from brain.agent.toolsets.travel import _midway_stays

    registry = _make_mock_registry()
    result = _midway_stays(
        registry,
        {
            "origin": "Gurgaon",
            "destination": "Dharamshala",
            "date_start": "2026-12-20",
            "date_end": "2026-12-21",
            "max_results": 3,
        },
    )
    assert result["option_count"] > 0
    assert result["corridor"] is not None
    assert result["options"][0]["stop_city"] in {"Chandigarh", "Ludhiana", "Anandpur Sahib", "Una"}


def test_answer_query_midway():
    from brain.agent.toolsets.travel import _answer_query

    registry = _make_mock_registry()
    result = _answer_query(
        registry,
        {
            "query": "find best hotels midway between Gurgaon and Dharamshala",
            "date_start": "2026-12-20",
            "date_end": "2026-12-21",
            "max_results": 3,
        },
    )
    assert result["intent"] == "midway_stay"
    assert len(result["recommendations"]) > 0
    assert result["confidence"] > 0.5


def test_semantic_preview():
    from brain.agent.toolsets.travel import _semantic_preview

    registry = _make_mock_registry()
    result = _semantic_preview(
        registry,
        {
            "query": "best hotels midway between Gurgaon and Dharamshala",
            "date_start": "2026-12-20",
            "date_end": "2026-12-21",
            "max_results": 3,
        },
    )
    assert result["intent"] == "midway_stay"
    assert "semantic_layers" in result
    assert "context" in result["semantic_layers"]


# ── Full E2E flow ──────────────────────────────────────────────────────


def test_full_agent_flow():
    """Simulate the full flow an LLM agent would execute."""
    from brain.agent.toolsets.travel import (
        _create_goal,
        _generate_plans,
        _simulate,
        _recommend,
        _book,
        _get_goal,
    )

    registry = _make_mock_registry()

    # 1. Create goal
    goal = _create_goal(
        registry,
        {
            "destination": "Goa",
            "origin": "DEL",
            "date_start": "2026-12-20",
            "date_end": "2026-12-25",
            "budget_amount": 60000,
            "preferences": {"direct_flights_only": False, "min_hotel_stars": 3},
        },
    )
    goal_id = goal["goal"]["goal_id"]

    # 2. Generate plans
    plans = _generate_plans(registry, {"goal_id": goal_id})
    assert plans["plan_count"] > 0

    # 3. Simulate risk
    sim = _simulate(registry, {"goal_id": goal_id, "num_simulations": 50})
    assert sim["status"] == "simulated"

    # 4. Get recommendation
    rec = _recommend(registry, {"goal_id": goal_id})
    assert rec["status"] == "recommended"
    plan_id = rec["recommended_plan"]["plan_id"]

    # 5. Book
    booking = _book(registry, {"goal_id": goal_id, "plan_id": plan_id, "confirm": True})
    assert booking["status"] == "booked"

    # 6. Verify final state
    detail = _get_goal(registry, {"goal_id": goal_id})
    assert detail["goal"]["status"] == "monitoring"
    event_types = [e["event_type"] for e in detail["events"]]
    assert "goal_created" in event_types
    assert "status_changed" in event_types
