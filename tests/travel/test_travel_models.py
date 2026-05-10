"""Tests for travel data models."""

from __future__ import annotations

from brain.travel.models import (
    DisruptionAlert,
    FlightSearchResult,
    HotelSearchResult,
    SimulationResult,
    TravelEvent,
    TravelGoal,
    TravelPlan,
    TravelPlanComponent,
    TravelPreference,
)


def test_travel_goal_frozen():
    goal = TravelGoal(goal_id="g1", destination="Goa", origin="DEL")
    assert goal.goal_id == "g1"
    assert goal.destination == "Goa"
    assert goal.status == "planning"
    try:
        goal.status = "booked"  # type: ignore[misc]
        assert False, "Should be frozen"
    except AttributeError:
        pass


def test_travel_goal_to_dict():
    goal = TravelGoal(
        goal_id="g1",
        destination="Goa",
        origin="DEL",
        budget_amount=50000,
        preferences={"direct_flights_only": True},
    )
    d = goal.to_dict()
    assert d["goal_id"] == "g1"
    assert d["budget_amount"] == 50000
    assert d["preferences"]["direct_flights_only"] is True
    # Verify copy
    d["preferences"]["extra"] = True
    assert "extra" not in goal.preferences


def test_travel_event_to_dict():
    evt = TravelEvent(event_id="e1", goal_id="g1", event_type="created", payload={"k": "v"})
    d = evt.to_dict()
    assert d["event_id"] == "e1"
    assert d["payload"]["k"] == "v"


def test_travel_preference_to_dict():
    pref = TravelPreference(
        pref_id="p1", user_id="u1", category="flight", key="seat", value="window"
    )
    d = pref.to_dict()
    assert d["category"] == "flight"
    assert d["key"] == "seat"


def test_travel_plan_component_to_dict():
    comp = TravelPlanComponent(component_type="flight", provider="IndiGo", cost=4500)
    d = comp.to_dict()
    assert d["provider"] == "IndiGo"
    assert d["cost"] == 4500


def test_travel_plan_to_dict():
    comp = TravelPlanComponent(component_type="flight", provider="Air India", cost=5000)
    plan = TravelPlan(
        plan_id="pl1",
        goal_id="g1",
        total_cost=15000,
        components=[comp],
        scores={"total": 0.85},
    )
    d = plan.to_dict()
    assert len(d["components"]) == 1
    assert d["components"][0]["provider"] == "Air India"
    assert d["scores"]["total"] == 0.85


def test_flight_search_result_to_dict():
    f = FlightSearchResult(
        flight_id="fl1",
        airline="IndiGo",
        origin="DEL",
        destination="GOI",
        departure="2026-12-20T08:00",
        arrival="2026-12-20T10:35",
        duration_minutes=155,
        price=4500,
    )
    d = f.to_dict()
    assert d["airline"] == "IndiGo"
    assert d["duration_minutes"] == 155


def test_hotel_search_result_to_dict():
    h = HotelSearchResult(
        hotel_id="h1",
        name="Taj Goa",
        location="Goa",
        stars=5,
        check_in="2026-12-20",
        check_out="2026-12-25",
        price_per_night=15000,
        total_price=75000,
        amenities=["pool", "spa"],
    )
    d = h.to_dict()
    assert d["stars"] == 5
    assert len(d["amenities"]) == 2


def test_simulation_result_to_dict():
    s = SimulationResult(plan_id="pl1", num_simulations=100, delay_probability=0.15)
    d = s.to_dict()
    assert d["num_simulations"] == 100


def test_disruption_alert_to_dict():
    a = DisruptionAlert(
        alert_id="a1",
        goal_id="g1",
        alert_type="flight_delayed",
        severity="medium",
        description="45 min delay",
    )
    d = a.to_dict()
    assert d["alert_type"] == "flight_delayed"
    assert d["severity"] == "medium"
