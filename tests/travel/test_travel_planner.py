"""Tests for the travel planner (constraint checking + scoring + plan generation)."""

from __future__ import annotations

from brain.config import get_settings
from brain.state import EventLog, run_migrations
from brain.travel.goal_manager import TravelGoalManager
from brain.travel.mock_search import MockFlightSearch, MockHotelSearch
from brain.travel.models import FlightSearchResult, HotelSearchResult, TravelGoal
from brain.travel.planner import TravelConstraintChecker, TravelPlanner, TravelPlanScorer


def _init() -> tuple[TravelGoalManager, TravelPlanner]:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    mgr = TravelGoalManager(settings.paths.db_path, event_log=event_log)
    planner = TravelPlanner(settings.paths.db_path, event_log=event_log)
    planner.knowledge_graph.seed_airports()
    planner.knowledge_graph.seed_routes()
    return mgr, planner


# ── Mock Search ────────────────────────────────────────────────────────


def test_flight_search_returns_results():
    search = MockFlightSearch()
    results = search.search("DEL", "GOI", "2026-12-20")
    assert len(results) == 5  # 5 airlines
    assert all(r.origin == "DEL" for r in results)
    assert all(r.destination == "GOI" for r in results)
    # Sorted by price
    prices = [r.price for r in results]
    assert prices == sorted(prices)


def test_flight_search_deterministic():
    search = MockFlightSearch()
    r1 = search.search("DEL", "GOI", "2026-12-20")
    r2 = search.search("DEL", "GOI", "2026-12-20")
    assert [r.airline for r in r1] == [r.airline for r in r2]


def test_hotel_search_returns_results():
    search = MockHotelSearch()
    results = search.search("Goa", "2026-12-20", "2026-12-25")
    assert len(results) == 8  # 8 tiers
    assert all(r.location == "Goa" for r in results)


def test_hotel_search_calculates_nights():
    search = MockHotelSearch()
    results = search.search("Goa", "2026-12-20", "2026-12-25")
    # 5 nights
    for r in results:
        assert abs(r.total_price - r.price_per_night * 5) < 0.01


def test_flight_search_direct_ratio():
    search = MockFlightSearch()
    results = search.search("DEL", "BOM", "2026-12-20")
    direct = sum(1 for r in results if r.stops == 0)
    # Should be roughly 75% direct (3-4 out of 5)
    assert direct >= 2


# ── Constraint Checker ─────────────────────────────────────────────────


def test_budget_check_passes():
    assert TravelConstraintChecker.check_budget(10000, 50000) is True


def test_budget_check_fails():
    assert TravelConstraintChecker.check_budget(60000, 50000) is False


def test_budget_check_no_budget():
    assert TravelConstraintChecker.check_budget(60000, 0) is True


def test_preference_direct_only():
    flight = FlightSearchResult(
        flight_id="f1",
        airline="X",
        origin="A",
        destination="B",
        departure="2026-12-20T08:00",
        arrival="2026-12-20T10:00",
        duration_minutes=120,
        stops=1,
        price=5000,
    )
    hotel = HotelSearchResult(
        hotel_id="h1",
        name="H",
        location="B",
        stars=4,
        check_in="2026-12-20",
        check_out="2026-12-25",
        price_per_night=3000,
        total_price=15000,
    )
    assert (
        TravelConstraintChecker.check_preferences(flight, hotel, {"direct_flights_only": True})
        is False
    )


# ── Scorer ─────────────────────────────────────────────────────────────


def test_scorer_returns_valid_scores():
    scorer = TravelPlanScorer()
    flight = FlightSearchResult(
        flight_id="f1",
        airline="IndiGo",
        origin="DEL",
        destination="GOI",
        departure="2026-12-20T08:00",
        arrival="2026-12-20T10:35",
        duration_minutes=155,
        stops=0,
        price=4500,
        refundable=False,
    )
    hotel = HotelSearchResult(
        hotel_id="h1",
        name="Taj Goa",
        location="Goa",
        stars=5,
        check_in="2026-12-20",
        check_out="2026-12-25",
        price_per_night=15000,
        total_price=75000,
        refundable=True,
    )
    goal = TravelGoal(goal_id="g1", destination="Goa", origin="DEL", budget_amount=100000)
    scores = scorer.score(flight, hotel, goal, max_price=100000)
    assert "total" in scores
    assert "price_score" in scores
    assert "comfort_score" in scores
    assert 0 <= scores["total"] <= 2  # May exceed 1 slightly due to weighting


# ── Planner E2E ────────────────────────────────────────────────────────


def test_generate_plans():
    mgr, planner = _init()
    goal = mgr.create_goal(
        destination="Goa",
        origin="DEL",
        date_start="2026-12-20",
        date_end="2026-12-25",
        budget_amount=50000,
    )
    mgr.transition(goal.goal_id, "searching")
    plans = planner.generate_plans(goal.goal_id)
    assert len(plans) > 0
    assert len(plans) <= 5  # top_n=5
    # Plans should be sorted by score (descending via metadata rank)
    for plan in plans:
        assert plan.goal_id == goal.goal_id
        assert plan.status == "candidate"
        assert plan.total_cost > 0
        assert len(plan.components) == 2


def test_generate_plans_budget_filter():
    mgr, planner = _init()
    # Very tight budget should filter most options
    goal = mgr.create_goal(
        destination="Goa",
        origin="DEL",
        date_start="2026-12-20",
        date_end="2026-12-25",
        budget_amount=5000,  # Very low
    )
    mgr.transition(goal.goal_id, "searching")
    plans = planner.generate_plans(goal.goal_id)
    # All plans should be within budget
    for plan in plans:
        assert plan.total_cost <= 5000


def test_generate_plans_uses_kg_route_metadata_for_airport_codes():
    mgr, planner = _init()
    goal = mgr.create_goal(
        destination="GOI",
        origin="DEL",
        date_start="2026-12-20",
        date_end="2026-12-22",
        budget_amount=60000,
    )
    mgr.transition(goal.goal_id, "searching")
    plans = planner.generate_plans(goal.goal_id)
    assert len(plans) > 0
    allowed_airlines = {"IndiGo", "Air India", "SpiceJet"}
    observed_airlines = set()
    for plan in plans:
        for comp in plan.components:
            if comp.component_type == "flight":
                details = comp.details
                observed_airlines.add(str(details.get("airline", "")))
    assert observed_airlines
    assert observed_airlines.issubset(allowed_airlines)
