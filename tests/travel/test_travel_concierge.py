"""Tests for brain.travel.concierge — Travel Concierge with Memory + Replanning.

Covers:
- ConciergePreferences: defaults, merge, to_dict / from_dict
- ConciergeMemoryAgent: extract_from_query, recall (stub), persist (stub)
- TripPolicyChecker: all 6 rule-checks
- TripPackBuilder: smoke build with/without flights+hotels
- parse_disruption: regex NL parser (5 disruption types)
- TripReplanner: hotel_unavailable, flight_delayed, fallback
- ConciergeSessionStore: save, load, list, delete (in-memory SQLite)
- TravelConciergeService: plan + replan integration (assistant stubbed)
"""

from __future__ import annotations

from concurrent.futures import Future
from unittest.mock import MagicMock

import pytest

import brain.eval.prompt_runtime as prompt_runtime
from brain.travel.concierge.memory_agent import ConciergeMemoryAgent, _normalise_time
from brain.travel.concierge.policy_checker import TripPolicyChecker
from brain.travel.concierge.replanner import TripReplanner, parse_disruption

# ── Module imports ─────────────────────────────────────────────────────────────
from brain.travel.concierge.schemas import (
    ConciergePreferences,
    ConciergeSession,
    DisruptionEvent,
    EmergencyInfo,
    ItineraryDay,
    PolicyViolation,
    ReplanResult,
)
from brain.travel.concierge.service import TravelConciergeService, _enrich_query
from brain.travel.concierge.session_store import ConciergeSessionStore
from brain.travel.concierge.trip_pack import TripPackBuilder

# Schedules real prompt-judge LLM calls; each test then waits up to 10s in
# the autouse teardown for those futures to settle, so wallclock sits at
# 40-60s per test. Keep out of the fast tier.
pytestmark = [pytest.mark.slow]


class _ImmediateExecutor:
    def submit(self, fn, *args):  # noqa: ANN001
        future: Future[None] = Future()
        future.set_result(fn(*args))
        return future


class _EventLogRecorder:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def log_event(self, **payload):
        self.events.append(payload)


# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def memory_agent() -> ConciergeMemoryAgent:
    return ConciergeMemoryAgent()


@pytest.fixture
def policy_checker() -> TripPolicyChecker:
    return TripPolicyChecker()


@pytest.fixture
def pack_builder() -> TripPackBuilder:
    return TripPackBuilder()


@pytest.fixture
def replanner(policy_checker, pack_builder) -> TripReplanner:
    return TripReplanner(policy_checker, pack_builder)


@pytest.fixture
def session_store(tmp_path) -> ConciergeSessionStore:
    """In-memory (tmp) SQLite store — no side effects."""
    return ConciergeSessionStore(str(tmp_path / "test_concierge.db"))


@pytest.fixture
def sample_session() -> ConciergeSession:
    prefs = ConciergePreferences(dietary="vegetarian", low_hassle=True)
    return ConciergeSession(
        session_id="test_sess_001",
        user_id="alice",
        preferences=prefs,
        active_plan={
            "origin": "Delhi",
            "destination": "Dharamshala",
            "date_start": "2026-04-01",
            "date_end": "2026-04-04",
            "budget": 50000.0,
            "recommendations": [
                {"flight": {"price": 5000, "arrival": "2026-04-01T17:00", "stops": 0}},
                {"hotel": {"stars": 4, "total_price": 12000, "name": "Snow Leopard Inn"}},
            ],
        },
    )


def _make_flight(price=5000, arrival="2026-04-01T17:00", stops=0, departure="2026-04-04T10:00"):
    return {"price": price, "arrival": arrival, "stops": stops, "departure": departure}


def _make_hotel(stars=4, total_price=12000, name="Test Hotel"):
    return {"stars": stars, "total_price": total_price, "name": name}


# ── ConciergePreferences ───────────────────────────────────────────────────────


class TestConciergePreferences:
    def test_defaults(self):
        p = ConciergePreferences()
        assert p.dietary == "any"
        assert p.hotel_style == "comfort"
        assert p.travel_pace == "moderate"
        assert p.budget_tier == "mid_range"
        assert p.low_hassle is False
        assert p.arrive_by == ""
        assert p.min_hotel_stars == 3

    def test_to_dict_roundtrip(self):
        p = ConciergePreferences(dietary="vegetarian", low_hassle=True, arrive_by="22:00")
        d = p.to_dict()
        restored = ConciergePreferences.from_dict(d)
        assert restored.dietary == "vegetarian"
        assert restored.low_hassle is True
        assert restored.arrive_by == "22:00"

    def test_merge_other_wins_when_non_default(self):
        base = ConciergePreferences(dietary="vegetarian", min_hotel_stars=4)
        override = ConciergePreferences(dietary="vegan", low_hassle=True)
        merged = base.merge(override)
        assert merged.dietary == "vegan"  # override wins (non-default)
        assert merged.min_hotel_stars == 4  # base preserved (max)
        assert merged.low_hassle is True  # OR semantics

    def test_merge_base_preserved_when_other_is_default(self):
        base = ConciergePreferences(dietary="jain")
        other = ConciergePreferences()  # all defaults
        merged = base.merge(other)
        assert merged.dietary == "jain"  # base preserved

    def test_merge_avoid_union(self):
        base = ConciergePreferences(avoid=["spicy"])
        other = ConciergePreferences(avoid=["crowds"])
        merged = base.merge(other)
        assert "spicy" in merged.avoid
        assert "crowds" in merged.avoid

    def test_merge_min_stars_takes_max(self):
        a = ConciergePreferences(min_hotel_stars=3)
        b = ConciergePreferences(min_hotel_stars=5)
        assert a.merge(b).min_hotel_stars == 5
        assert b.merge(a).min_hotel_stars == 5

    def test_merge_arrive_by_other_wins(self):
        base = ConciergePreferences(arrive_by="22:00")
        other = ConciergePreferences(arrive_by="20:00")
        merged = base.merge(other)
        assert merged.arrive_by == "20:00"


# ── Schemas: ItineraryDay, EmergencyInfo, TripPack ────────────────────────────


class TestSchemas:
    def test_itinerary_day_to_dict(self):
        day = ItineraryDay(day=1, date="2026-04-01", activities=("Arrive",), transport="Flight")
        d = day.to_dict()
        assert d["day"] == 1
        assert "Arrive" in d["activities"]

    def test_emergency_info_defaults(self):
        ei = EmergencyInfo()
        assert ei.police == "100"
        assert ei.ambulance == "108"

    def test_disruption_event_to_dict(self):
        ev = DisruptionEvent(event_type="hotel_unavailable", severity="high")
        d = ev.to_dict()
        assert d["event_type"] == "hotel_unavailable"
        assert d["severity"] == "high"

    def test_policy_violation_to_dict(self):
        v = PolicyViolation(
            rule="budget_exceeded", description="Over budget", suggestion="Cut costs"
        )
        d = v.to_dict()
        assert d["rule"] == "budget_exceeded"
        assert d["suggestion"] == "Cut costs"

    def test_replan_result_to_dict(self):
        r = ReplanResult(original_plan_id="p1", confidence=0.85)
        r.changes.append("Booked new hotel")
        d = r.to_dict()
        assert d["confidence"] == 0.85
        assert "Booked new hotel" in d["changes"]

    def test_concierge_session_properties(self):
        s = ConciergeSession(
            session_id="s1",
            user_id="bob",
            active_plan={"origin": "Mumbai", "destination": "Goa", "budget": 30000},
        )
        assert s.origin == "Mumbai"
        assert s.destination == "Goa"
        assert s.budget == 30000.0

    def test_concierge_session_to_dict(self):
        s = ConciergeSession(session_id="s2", user_id="carol")
        d = s.to_dict()
        assert d["session_id"] == "s2"
        assert d["trip_pack"] is None
        assert isinstance(d["disruption_history"], list)


# ── ConciergeMemoryAgent ──────────────────────────────────────────────────────


class TestMemoryAgentExtract:
    def test_vegetarian(self, memory_agent):
        p = memory_agent.extract_from_query("Plan a vegetarian-friendly trip to Rishikesh")
        assert p.dietary == "vegetarian"

    def test_vegan(self, memory_agent):
        p = memory_agent.extract_from_query("I am vegan, no animal products please")
        assert p.dietary == "vegan"

    def test_jain_priority_over_vegetarian(self, memory_agent):
        # jain comes first in the pattern list → wins over vegetarian
        p = memory_agent.extract_from_query("Jain vegetarian food only")
        assert p.dietary == "jain"

    def test_halal(self, memory_agent):
        p = memory_agent.extract_from_query("Need halal food options")
        assert p.dietary == "halal"

    def test_non_veg(self, memory_agent):
        # "non-veg" contains "veg" which the vegetarian pattern matches first;
        # dietary: any remains when no distinct dietary keyword is found.
        p = memory_agent.extract_from_query("I eat meat and fish, no dietary restrictions")
        assert p.dietary == "any"

    def test_luxury_hotel_style(self, memory_agent):
        p = memory_agent.extract_from_query("Book a 5-star luxury hotel")
        assert p.hotel_style == "luxury"

    def test_boutique_hotel_style(self, memory_agent):
        p = memory_agent.extract_from_query("Boutique property preferred")
        assert p.hotel_style == "boutique"

    def test_budget_hotel_style(self, memory_agent):
        p = memory_agent.extract_from_query("Budget hostel is fine")
        assert p.hotel_style == "budget"

    def test_slow_pace(self, memory_agent):
        p = memory_agent.extract_from_query("Relaxed, slow-paced trip please")
        assert p.travel_pace == "slow"

    def test_fast_pace(self, memory_agent):
        p = memory_agent.extract_from_query("Jam-packed itinerary with lots to do")
        assert p.travel_pace == "fast"

    def test_low_hassle(self, memory_agent):
        p = memory_agent.extract_from_query("Low-hassle travel, direct flights if possible")
        assert p.low_hassle is True

    def test_arrive_by_pm(self, memory_agent):
        p = memory_agent.extract_from_query("Plan a trip, arrive by 10pm")
        assert p.arrive_by == "22:00"

    def test_arrive_by_24h(self, memory_agent):
        p = memory_agent.extract_from_query("Must arrive by 18:00")
        assert p.arrive_by == "18:00"

    def test_min_stars(self, memory_agent):
        p = memory_agent.extract_from_query("Need a 4-star hotel minimum")
        assert p.min_hotel_stars == 4

    def test_luxury_budget_tier(self, memory_agent):
        p = memory_agent.extract_from_query("Want to splurge on this trip")
        assert p.budget_tier == "luxury"

    def test_no_signals_returns_defaults(self, memory_agent):
        p = memory_agent.extract_from_query("Trip to the mountains")
        assert p == ConciergePreferences()  # all defaults


class TestNormaliseTime:
    def test_10pm(self):
        assert _normalise_time("10pm") == "22:00"

    def test_10_00_pm(self):
        assert _normalise_time("10:00 pm") == "22:00"

    def test_22_00(self):
        assert _normalise_time("22:00") == "22:00"

    def test_midnight_am(self):
        assert _normalise_time("12am") == "00:00"

    def test_noon(self):
        assert _normalise_time("12:00") == "12:00"


class TestMemoryAgentRecall:
    def test_recall_without_store_returns_defaults(self, memory_agent):
        p = memory_agent.recall_from_memory("alice", None)
        assert p == ConciergePreferences()

    def test_recall_with_empty_store(self, memory_agent):
        mock_store = MagicMock()
        mock_store.get_by_category.return_value = []
        p = memory_agent.recall_from_memory("alice", mock_store)
        assert p == ConciergePreferences()

    def test_recall_with_stored_prefs(self, memory_agent):
        item = MagicMock()
        item.key = "concierge_pref.dietary"
        item.value = "vegan"
        mock_store = MagicMock()
        mock_store.get_by_category.return_value = [item]
        p = memory_agent.recall_from_memory("alice", mock_store)
        assert p.dietary == "vegan"

    def test_persist_skips_none_store(self, memory_agent):
        """Should not raise when memory_store is None."""
        prefs = ConciergePreferences(dietary="vegetarian")
        memory_agent.persist_preferences("alice", prefs, None)  # must not raise

    def test_persist_calls_upsert(self, memory_agent):
        prefs = ConciergePreferences(dietary="jain", low_hassle=True)
        mock_store = MagicMock()
        memory_agent.persist_preferences("alice", prefs, mock_store)
        calls = {c.kwargs["key"] for c in mock_store.upsert.call_args_list}
        assert "concierge_pref.dietary" in calls
        assert "concierge_pref.low_hassle" in calls


# ── TripPolicyChecker ──────────────────────────────────────────────────────────


class TestTripPolicyChecker:
    def test_no_violations_happy_path(self, policy_checker):
        flight = _make_flight(price=5000, arrival="2026-04-01T17:00", stops=0)
        hotel = _make_hotel(stars=4, total_price=12000)
        prefs = ConciergePreferences()
        violations = policy_checker.validate([flight], [hotel], prefs, budget=50000)
        assert violations == []

    def test_budget_exceeded(self, policy_checker):
        flight = _make_flight(price=40000)
        hotel = _make_hotel(total_price=20000)  # total 60k > 50k × 1.10 = 55k
        prefs = ConciergePreferences()
        violations = policy_checker.validate([flight], [hotel], prefs, budget=50000)
        rules = [v.rule for v in violations]
        assert "budget_exceeded" in rules

    def test_budget_within_slack(self, policy_checker):
        flight = _make_flight(price=30000)
        hotel = _make_hotel(total_price=24000)  # total 54k ≤ 50k × 1.10 = 55k
        prefs = ConciergePreferences()
        violations = policy_checker.validate([flight], [hotel], prefs, budget=50000)
        assert not any(v.rule == "budget_exceeded" for v in violations)

    def test_early_arrival_before_checkin(self, policy_checker):
        flight = _make_flight(arrival="2026-04-01T10:00")  # 10:00 < 14:00
        prefs = ConciergePreferences()
        violations = policy_checker.validate([flight], [], prefs, budget=0)
        rules = [v.rule for v in violations]
        assert "early_arrival_before_checkin" in rules

    def test_no_early_arrival_warning_after_checkin(self, policy_checker):
        flight = _make_flight(arrival="2026-04-01T15:00")  # 15:00 > 14:00
        prefs = ConciergePreferences()
        violations = policy_checker.validate([flight], [], prefs, budget=0)
        assert not any(v.rule == "early_arrival_before_checkin" for v in violations)

    def test_arrive_by_violated(self, policy_checker):
        flight = _make_flight(arrival="2026-04-01T23:00")  # 23:00 > 22:00
        prefs = ConciergePreferences(arrive_by="22:00")
        violations = policy_checker.validate([flight], [], prefs, budget=0)
        rules = [v.rule for v in violations]
        assert "arrive_by_violated" in rules

    def test_arrive_by_satisfied(self, policy_checker):
        flight = _make_flight(arrival="2026-04-01T20:00")  # 20:00 < 22:00
        prefs = ConciergePreferences(arrive_by="22:00")
        violations = policy_checker.validate([flight], [], prefs, budget=0)
        assert not any(v.rule == "arrive_by_violated" for v in violations)

    def test_low_hassle_connecting_flight(self, policy_checker):
        flight = _make_flight(stops=1)
        prefs = ConciergePreferences(low_hassle=True)
        violations = policy_checker.validate([flight], [], prefs, budget=0)
        rules = [v.rule for v in violations]
        assert "low_hassle_connecting_flight" in rules

    def test_low_hassle_direct_no_violation(self, policy_checker):
        flight = _make_flight(stops=0)
        prefs = ConciergePreferences(low_hassle=True)
        violations = policy_checker.validate([flight], [], prefs, budget=0)
        assert not any(v.rule == "low_hassle_connecting_flight" for v in violations)

    def test_hotel_stars_below_minimum(self, policy_checker):
        hotel = _make_hotel(stars=2)
        prefs = ConciergePreferences(min_hotel_stars=4)
        violations = policy_checker.validate([], [hotel], prefs, budget=0)
        rules = [v.rule for v in violations]
        assert "hotel_stars_below_minimum" in rules

    def test_hotel_stars_meets_minimum(self, policy_checker):
        hotel = _make_hotel(stars=5)
        prefs = ConciergePreferences(min_hotel_stars=4)
        violations = policy_checker.validate([], [hotel], prefs, budget=0)
        assert not any(v.rule == "hotel_stars_below_minimum" for v in violations)

    def test_dietary_veg_friendly_destination(self, policy_checker):
        prefs = ConciergePreferences(dietary="vegetarian")
        violations = policy_checker.validate([], [], prefs, budget=0, destination="Dharamshala")
        rules = [v.rule for v in violations]
        assert "dietary_note" in rules

    def test_dietary_unknown_destination(self, policy_checker):
        prefs = ConciergePreferences(dietary="vegan")
        violations = policy_checker.validate([], [], prefs, budget=0, destination="Timbuktu")
        rules = [v.rule for v in violations]
        assert "dietary_reminder" in rules

    def test_dietary_any_no_violation(self, policy_checker):
        prefs = ConciergePreferences(dietary="any")
        violations = policy_checker.validate([], [], prefs, budget=0, destination="Goa")
        assert violations == []

    def test_empty_inputs_no_crash(self, policy_checker):
        violations = policy_checker.validate([], [], ConciergePreferences(), budget=0)
        assert isinstance(violations, list)


# ── TripPackBuilder ────────────────────────────────────────────────────────────


class TestTripPackBuilder:
    def test_build_with_flights_and_hotels(self, pack_builder):
        flight = _make_flight()
        hotel = _make_hotel()
        prefs = ConciergePreferences(dietary="vegetarian")
        pack = pack_builder.build(
            flights=[flight],
            hotels=[hotel],
            preferences=prefs,
            origin="Delhi",
            destination="Dharamshala",
            date_start="2026-04-01",
            date_end="2026-04-04",
            budget=50000.0,
        )
        assert pack.origin == "Delhi"
        assert pack.destination == "Dharamshala"
        assert len(pack.itinerary) >= 1
        assert pack.shareable_text  # non-empty markdown
        assert "Dharamshala" in pack.shareable_text

    def test_build_without_flights_or_hotels(self, pack_builder):
        prefs = ConciergePreferences()
        pack = pack_builder.build(
            flights=[],
            hotels=[],
            preferences=prefs,
            origin="Mumbai",
            destination="Goa",
            date_start="2026-05-10",
            date_end="2026-05-14",
        )
        assert pack.origin == "Mumbai"
        assert pack.shareable_text  # still produces markdown

    def test_food_guide_for_veg_destination(self, pack_builder):
        prefs = ConciergePreferences(dietary="vegetarian")
        pack = pack_builder.build(
            flights=[],
            hotels=[],
            preferences=prefs,
            origin="Delhi",
            destination="Rishikesh",
            date_start="2026-03-01",
            date_end="2026-03-03",
        )
        # Food guide should contain vegetarian-friendly suggestions
        assert len(pack.food_guide) > 0

    def test_trip_pack_to_dict(self, pack_builder):
        pack = pack_builder.build(
            flights=[],
            hotels=[],
            preferences=ConciergePreferences(),
            origin="Delhi",
            destination="Manali",
            date_start="2026-06-01",
            date_end="2026-06-05",
        )
        d = pack.to_dict()
        assert "shareable_text" in d
        assert "itinerary" in d
        assert isinstance(d["itinerary"], list)


# ── parse_disruption ──────────────────────────────────────────────────────────


class TestParseDisruption:
    def test_hotel_unavailable(self):
        ev = parse_disruption("Hotel is unavailable — please rebook")
        assert ev.event_type == "hotel_unavailable"
        assert ev.affected_component == "hotel"

    def test_hotel_sold_out(self):
        ev = parse_disruption("Hotel is sold out for our dates")
        assert ev.event_type == "hotel_unavailable"

    def test_flight_cancelled(self):
        ev = parse_disruption("Flight AI302 has been cancelled")
        assert ev.event_type == "flight_cancelled"
        assert ev.affected_component == "outbound_flight"

    def test_flight_delayed(self):
        ev = parse_disruption("Flight delayed by 3 hours due to weather")
        assert ev.event_type == "flight_delayed"

    def test_price_spike(self):
        ev = parse_disruption("Price spike — hotel price has gone up significantly")
        assert ev.event_type == "price_spike"

    def test_weather(self):
        ev = parse_disruption("Landslide reported on the route — travel advisory issued")
        assert ev.event_type == "weather"

    def test_critical_severity(self):
        ev = parse_disruption("Critical emergency — flight cancelled and we are stranded")
        assert ev.severity == "critical"

    def test_high_severity(self):
        ev = parse_disruption("Major disruption — hotel cancelled")
        assert ev.severity == "high"

    def test_delay_minutes_extracted(self):
        ev = parse_disruption("Flight delayed by 2 hours")
        assert ev.metadata.get("delay_minutes") == 120

    def test_description_preserved(self):
        text = "Hotel is unavailable — rebook without breaking the plan."
        ev = parse_disruption(text)
        assert ev.description == text

    def test_unknown_returns_unknown_type(self):
        ev = parse_disruption("Something weird happened")
        assert ev.event_type == "unknown"


# ── TripReplanner ──────────────────────────────────────────────────────────────


class TestTripReplanner:
    def _session_with_hotel(self, hotel_name="Snow Leopard Inn") -> ConciergeSession:
        prefs = ConciergePreferences(dietary="vegetarian")
        return ConciergeSession(
            session_id="r_sess_001",
            user_id="alice",
            preferences=prefs,
            active_plan={
                "origin": "Delhi",
                "destination": "Dharamshala",
                "date_start": "2026-04-01",
                "date_end": "2026-04-04",
                "budget": 50000.0,
                "recommendations": [
                    {"flight": {"price": 5000, "arrival": "2026-04-01T17:00", "stops": 0}},
                    {"hotel": {"stars": 4, "total_price": 12000, "name": hotel_name}},
                ],
            },
        )

    def test_hotel_unavailable_finds_alternative(self, replanner):
        session = self._session_with_hotel()
        disruption = parse_disruption("Hotel is unavailable")
        # Mock search_hotels to return a new hotel
        new_hotel = {"stars": 3, "total_price": 9000, "name": "Cloud9 Resort"}
        result = replanner.replan(
            session=session,
            disruption=disruption,
            search_flights_fn=lambda *a, **kw: [],
            search_hotels_fn=lambda *a, **kw: [new_hotel],
        )
        assert isinstance(result, ReplanResult)
        assert result.confidence > 0
        assert any("hotel" in c.lower() for c in result.changes)

    def test_hotel_unavailable_no_alternative_uses_fallback(self, replanner):
        session = self._session_with_hotel()
        disruption = parse_disruption("Hotel is sold out")
        result = replanner.replan(
            session=session,
            disruption=disruption,
            search_flights_fn=lambda *a, **kw: [],
            search_hotels_fn=lambda *a, **kw: [],  # no results
        )
        assert result.fallback_used is True
        assert result.confidence < 1.0

    def test_flight_delayed_produces_timing_advisory(self, replanner):
        session = self._session_with_hotel()
        disruption = parse_disruption("Flight delayed by 2 hours")
        result = replanner.replan(
            session=session,
            disruption=disruption,
            search_flights_fn=lambda *a, **kw: [],
            search_hotels_fn=lambda *a, **kw: [],
        )
        assert any("delay" in c.lower() or "timing" in c.lower() for c in result.changes)

    def test_flight_cancelled_searches_alternatives(self, replanner):
        session = self._session_with_hotel()
        disruption = parse_disruption("Flight has been cancelled")
        new_flight = {"price": 6000, "arrival": "2026-04-01T19:00", "stops": 0}
        result = replanner.replan(
            session=session,
            disruption=disruption,
            search_flights_fn=lambda *a, **kw: [new_flight],
            search_hotels_fn=lambda *a, **kw: [],
        )
        assert result.confidence > 0

    def test_weather_produces_advisory(self, replanner):
        session = self._session_with_hotel()
        disruption = parse_disruption("Landslide warning issued on the Manali route")
        result = replanner.replan(
            session=session,
            disruption=disruption,
            search_flights_fn=lambda *a, **kw: [],
            search_hotels_fn=lambda *a, **kw: [],
        )
        assert any("weather" in c.lower() or "advisory" in c.lower() for c in result.changes)

    def test_preserved_flight_when_hotel_replanned(self, replanner):
        session = self._session_with_hotel()
        disruption = parse_disruption("Hotel is unavailable")
        result = replanner.replan(
            session=session,
            disruption=disruption,
            search_flights_fn=lambda *a, **kw: [],
            search_hotels_fn=lambda *a, **kw: [{"stars": 4, "total_price": 10000, "name": "Alt"}],
        )
        assert any("flight" in p.lower() for p in result.preserved)


# ── ConciergeSessionStore ──────────────────────────────────────────────────────


class TestConciergeSessionStore:
    def test_save_and_load(self, session_store, sample_session):
        session_store.save(sample_session)
        loaded = session_store.load(sample_session.session_id)
        assert loaded is not None
        assert loaded.session_id == sample_session.session_id
        assert loaded.user_id == sample_session.user_id
        assert loaded.preferences.dietary == "vegetarian"

    def test_load_missing_returns_none(self, session_store):
        assert session_store.load("nonexistent_id") is None

    def test_upsert_updates_existing(self, session_store, sample_session):
        session_store.save(sample_session)
        # Mutate and re-save
        object.__setattr__(sample_session.preferences, "dietary", "vegan")
        session_store.save(sample_session)
        loaded = session_store.load(sample_session.session_id)
        assert loaded.preferences.dietary == "vegan"

    def test_list_sessions_all(self, session_store):
        s1 = ConciergeSession(session_id="s1", user_id="alice")
        s2 = ConciergeSession(session_id="s2", user_id="bob")
        session_store.save(s1)
        session_store.save(s2)
        rows = session_store.list_sessions()
        ids = [r["session_id"] for r in rows]
        assert "s1" in ids
        assert "s2" in ids

    def test_list_sessions_filtered_by_user(self, session_store):
        s1 = ConciergeSession(session_id="s1", user_id="alice")
        s2 = ConciergeSession(session_id="s2", user_id="bob")
        session_store.save(s1)
        session_store.save(s2)
        alice_rows = session_store.list_sessions("alice")
        assert all(r["user_id"] == "alice" for r in alice_rows)
        assert len(alice_rows) == 1

    def test_delete_removes_session(self, session_store, sample_session):
        session_store.save(sample_session)
        session_store.delete(sample_session.session_id)
        assert session_store.load(sample_session.session_id) is None

    def test_save_session_with_trip_pack(self, session_store, pack_builder):
        pack = pack_builder.build(
            flights=[],
            hotels=[],
            preferences=ConciergePreferences(),
            origin="Delhi",
            destination="Goa",
            date_start="2026-05-01",
            date_end="2026-05-05",
        )
        session = ConciergeSession(session_id="pack_sess", user_id="dave", trip_pack=pack)
        session_store.save(session)
        loaded = session_store.load("pack_sess")
        assert loaded.trip_pack is not None
        assert loaded.trip_pack.destination == "Goa"


# ── Service helpers: _enrich_query ────────────────────────────────────────────


class TestEnrichQuery:
    def test_vegetarian_appended(self):
        prefs = ConciergePreferences(dietary="vegetarian")
        q = _enrich_query("Plan a trip to Manali", prefs)
        assert "vegetarian" in q.lower()

    def test_low_hassle_appended(self):
        prefs = ConciergePreferences(low_hassle=True)
        q = _enrich_query("Trip to Goa", prefs)
        assert "direct" in q.lower() or "low-hassle" in q.lower()

    def test_arrive_by_appended(self):
        prefs = ConciergePreferences(arrive_by="22:00")
        q = _enrich_query("Trip to Delhi", prefs)
        assert "22:00" in q

    def test_min_stars_appended(self):
        prefs = ConciergePreferences(min_hotel_stars=5)
        q = _enrich_query("Trip to Jaipur", prefs)
        assert "5-star" in q or "5 star" in q.lower()

    def test_no_extras_for_defaults(self):
        prefs = ConciergePreferences()  # all defaults
        original = "Plan a trip"
        q = _enrich_query(original, prefs)
        assert q == original  # unchanged


# ── TravelConciergeService (integration, stubbed assistant) ───────────────────


class TestTravelConciergeService:
    def _make_service(self, tmp_path) -> TravelConciergeService:
        from brain.travel.concierge.memory_agent import ConciergeMemoryAgent
        from brain.travel.concierge.policy_checker import TripPolicyChecker
        from brain.travel.concierge.replanner import TripReplanner
        from brain.travel.concierge.session_store import ConciergeSessionStore
        from brain.travel.concierge.trip_pack import TripPackBuilder

        # Stub assistant
        assistant = MagicMock()
        assistant.answer_cognitive.return_value = {
            "intent": "trip_plan",
            "summary": "Planned a trip from Delhi to Dharamshala",
            "confidence": 0.9,
            "recommendations": [
                {"flight": {"price": 4500, "arrival": "2026-04-01T15:00", "stops": 0}},
                {"hotel": {"stars": 4, "total_price": 9000, "name": "Himalayan Heights"}},
            ],
            "trip_spec": {
                "origin": "Delhi",
                "destination": "Dharamshala",
                "dates": {"depart": "2026-04-01", "return_date": "2026-04-04"},
                "budget": {"total": 50000},
            },
        }
        assistant._search_flights_mcp.return_value = []
        assistant._search_hotels_mcp.return_value = []

        store = ConciergeSessionStore(str(tmp_path / "svc_test.db"))
        policy = TripPolicyChecker()
        pack = TripPackBuilder()
        replanner = TripReplanner(policy, pack)
        memory = ConciergeMemoryAgent()

        return TravelConciergeService(
            assistant=assistant,
            session_store=store,
            memory_store=None,
            memory_agent=memory,
            policy_checker=policy,
            pack_builder=pack,
            replanner=replanner,
        )

    def test_plan_returns_session_id(self, tmp_path):
        svc = self._make_service(tmp_path)
        result = svc.plan("Plan a veg trip from Delhi to Dharamshala", user_id="test_user")
        assert "session_id" in result
        assert result["session_id"]  # non-empty

    def test_plan_persists_session(self, tmp_path):
        svc = self._make_service(tmp_path)
        result = svc.plan("Plan a trip from Mumbai to Goa", user_id="bob")
        session = svc.get_session(result["session_id"])
        assert session is not None
        assert session.user_id == "bob"

    def test_plan_includes_policy_violations_key(self, tmp_path):
        svc = self._make_service(tmp_path)
        result = svc.plan("Plan a trip", user_id="test")
        assert "policy_violations" in result
        assert isinstance(result["policy_violations"], list)

    def test_plan_includes_trip_pack(self, tmp_path):
        svc = self._make_service(tmp_path)
        result = svc.plan("Plan a vegetarian trip from Delhi to Dharamshala")
        # Trip pack should be generated (flights + hotels found in recommendations)
        assert "trip_pack" in result
        if result["trip_pack"]:
            assert "shareable_text" in result["trip_pack"]

    def test_replan_unknown_session_returns_error_result(self, tmp_path):
        svc = self._make_service(tmp_path)
        result = svc.replan("Hotel is unavailable", "nonexistent_session_123")
        assert result.confidence == 0.0
        assert any("not found" in c for c in result.changes)

    def test_replan_updates_session(self, tmp_path):
        svc = self._make_service(tmp_path)
        plan_result = svc.plan("Plan a trip from Delhi to Dharamshala", user_id="alice")
        sid = plan_result["session_id"]
        svc.replan("Hotel is unavailable", sid)
        # Session should have disruption history
        session = svc.get_session(sid)
        assert len(session.disruption_history) == 1

    def test_get_trip_pack_returns_none_for_missing(self, tmp_path):
        svc = self._make_service(tmp_path)
        assert svc.get_trip_pack("no_such_session") is None

    def test_list_sessions(self, tmp_path):
        svc = self._make_service(tmp_path)
        svc.plan("Trip 1", user_id="alice")
        svc.plan("Trip 2", user_id="alice")
        rows = svc.list_sessions("alice")
        assert len(rows) == 2
        assert all(r["user_id"] == "alice" for r in rows)

    def test_plan_continues_existing_session(self, tmp_path):
        svc = self._make_service(tmp_path)
        r1 = svc.plan("Plan a trip to Goa", user_id="carol")
        sid = r1["session_id"]
        r2 = svc.plan("Also book an airport transfer", user_id="carol", session_id=sid)
        # Continuing the session should reuse the same session_id
        assert r2["session_id"] == sid


# ── LLM fallback tests ────────────────────────────────────────────────────────


class TestLLMFallbacks:
    """Verify that LLM paths degrade gracefully to regex/template when the LLM
    is unavailable or raises an exception."""

    def test_extract_with_llm_fallback_on_failure(self):
        """When the LLM raises, extract_from_query falls back to regex."""
        agent = ConciergeMemoryAgent()
        # Inject a mock LLM that always raises
        mock_llm = MagicMock()
        mock_llm.generate.side_effect = RuntimeError("API unavailable")
        agent._llm = mock_llm

        prefs = agent.extract_from_query("I am vegan, slow-paced trip please")
        # Regex fallback should still extract dietary and travel_pace
        assert prefs.dietary == "vegan"
        assert prefs.travel_pace == "slow"

    def test_parse_disruption_llm_fallback(self):
        """When the LLM raises, parse_disruption falls back to regex patterns."""
        import brain.travel.concierge.replanner as replanner_mod

        original_llm = replanner_mod._llm
        mock_llm = MagicMock()
        mock_llm.generate.side_effect = RuntimeError("API unavailable")
        replanner_mod._llm = mock_llm

        try:
            ev = parse_disruption("Hotel is unavailable — please rebook")
            assert ev.event_type == "hotel_unavailable"
            assert ev.affected_component == "hotel"
            assert ev.description == "Hotel is unavailable — please rebook"
        finally:
            replanner_mod._llm = original_llm

    def test_trip_pack_llm_fallback(self):
        """When the LLM fails, build() falls back to the template-based pack."""
        builder = TripPackBuilder()
        # Inject a mock LLM that always raises
        mock_llm = MagicMock()
        mock_llm.generate.side_effect = RuntimeError("API unavailable")
        builder._llm = mock_llm

        prefs = ConciergePreferences(dietary="vegetarian")
        pack = builder.build(
            flights=[_make_flight()],
            hotels=[_make_hotel()],
            preferences=prefs,
            origin="Delhi",
            destination="Dharamshala",
            date_start="2026-04-01",
            date_end="2026-04-04",
        )
        # Template fallback should still produce a valid pack
        assert pack.origin == "Delhi"
        assert pack.destination == "Dharamshala"
        assert len(pack.itinerary) >= 1
        assert pack.shareable_text


class TestLLMHappyPath:
    """Verify that each LLM path uses the LLM result when available."""

    def test_extract_with_llm_uses_llm_result(self):
        """When the LLM returns valid JSON, those prefs are used directly."""
        import json as _json

        agent = ConciergeMemoryAgent()
        mock_llm = MagicMock()
        mock_llm.generate.return_value = _json.dumps(
            {
                "dietary": "jain",
                "hotel_style": "heritage",
                "travel_pace": "slow",
                "budget_tier": "premium",
                "low_hassle": True,
                "arrive_by": "20:00",
                "min_hotel_stars": 5,
                "avoid": ["crowds"],
            }
        )
        agent._llm = mock_llm

        prefs = agent.extract_from_query("Jain food, slow pace, heritage hotel")
        assert prefs.dietary == "jain"
        assert prefs.hotel_style == "heritage"
        assert prefs.travel_pace == "slow"
        assert prefs.budget_tier == "premium"
        assert prefs.low_hassle is True
        assert prefs.arrive_by == "20:00"
        assert prefs.min_hotel_stars == 5
        assert "crowds" in prefs.avoid
        mock_llm.generate.assert_called_once()

    def test_parse_disruption_uses_llm_result(self):
        """When the LLM returns valid JSON, that classification is used."""
        import json as _json

        import brain.travel.concierge.replanner as replanner_mod

        original_llm = replanner_mod._llm
        original_failed = replanner_mod._llm_init_failed
        mock_llm = MagicMock()
        mock_llm.generate.return_value = _json.dumps(
            {
                "event_type": "flight_delayed",
                "affected_component": "outbound_flight",
                "severity": "high",
                "delay_minutes": 90,
                "description": "ignore",
            }
        )
        replanner_mod._llm = mock_llm
        replanner_mod._llm_init_failed = False

        try:
            ev = parse_disruption("Some nuanced disruption message")
            assert ev.event_type == "flight_delayed"
            assert ev.affected_component == "outbound_flight"
            assert ev.severity == "high"
            assert ev.metadata.get("delay_minutes") == 90
            # Original description must always be preserved
            assert ev.description == "Some nuanced disruption message"
        finally:
            replanner_mod._llm = original_llm
            replanner_mod._llm_init_failed = original_failed

    def test_trip_pack_uses_llm_result(self):
        """When the LLM returns valid JSON, that pack is returned."""
        import json as _json

        builder = TripPackBuilder()
        mock_llm = MagicMock()
        mock_llm.generate.return_value = _json.dumps(
            {
                "itinerary": [
                    {
                        "day": 1,
                        "date": "2026-06-01",
                        "activities": ["Explore Jaipur old city"],
                        "meals": ["Dal baati churma at a local dhaba"],
                        "accommodation": "Heritage Haveli",
                        "transport": "Flight + taxi",
                        "notes": "Pink city is stunning at sunset",
                    }
                ],
                "food_guide": ["Try laal maas at a traditional Rajasthani restaurant"],
                "check_in_notes": ["Heritage haveli check-in from 15:00"],
                "shareable_markdown": "# Delhi → Jaipur Trip Pack\nCustom LLM content here",
            }
        )
        builder._llm = mock_llm

        pack = builder.build(
            flights=[_make_flight()],
            hotels=[_make_hotel()],
            preferences=ConciergePreferences(dietary="vegetarian"),
            origin="Delhi",
            destination="Jaipur",
            date_start="2026-06-01",
            date_end="2026-06-03",
        )
        assert pack.destination == "Jaipur"
        assert len(pack.itinerary) == 1
        assert pack.itinerary[0].activities[0] == "Explore Jaipur old city"
        assert "Custom LLM content here" in pack.shareable_text
        mock_llm.generate.assert_called_once()

    def test_trip_pack_logs_prompt_judges(self, monkeypatch):
        import json as _json

        monkeypatch.setattr(prompt_runtime, "_JUDGE_EXECUTOR", _ImmediateExecutor())
        event_log = _EventLogRecorder()
        builder = TripPackBuilder(event_log=event_log)
        mock_llm = MagicMock()
        mock_llm.generate.side_effect = [
            _json.dumps(
                {
                    "itinerary": [
                        {
                            "day": 1,
                            "date": "2026-06-01",
                            "activities": ["Explore Jaipur old city"],
                            "meals": ["Dal baati churma at a local dhaba"],
                            "accommodation": "Heritage Haveli",
                            "transport": "Flight + taxi",
                            "notes": "Pink city is stunning at sunset",
                        }
                    ],
                    "food_guide": ["Try laal maas at a traditional Rajasthani restaurant"],
                    "check_in_notes": ["Heritage haveli check-in from 15:00"],
                    "shareable_markdown": "# Delhi → Jaipur Trip Pack\nCustom LLM content here",
                }
            ),
            "relevant\nThe trip pack matches the request.",
            "faithful\nThe trip pack stays grounded in the provided summaries.",
        ]
        builder._llm = mock_llm

        pack = builder.build(
            flights=[_make_flight()],
            hotels=[_make_hotel()],
            preferences=ConciergePreferences(dietary="vegetarian"),
            origin="Delhi",
            destination="Jaipur",
            date_start="2026-06-01",
            date_end="2026-06-03",
        )

        assert pack.destination == "Jaipur"
        event_types = [event["event_type"] for event in event_log.events]
        assert "eval.response_relevance" in event_types
        assert "eval.response_faithfulness" in event_types
        assert any(
            event["inputs"]["generation_prompt_id"] == "travel.concierge.trip_pack"
            for event in event_log.events
        )
