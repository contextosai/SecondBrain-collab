"""Tests for parallel MCP tool calls in TravelPocketAssistant._answer_trip_plan().

Verifies that flight and hotel searches are issued concurrently so the combined
latency is ~max(t_flights, t_hotels) rather than t_flights + t_hotels.
"""

from __future__ import annotations

import time
from typing import Any
from unittest.mock import patch

from brain.config import get_settings
from brain.state import run_migrations
from brain.travel.assistant import TravelPocketAssistant, _UserPrefs
from brain.travel.models import FlightSearchResult, HotelSearchResult


# ── Helpers ───────────────────────────────────────────────────────────


def _make_assistant() -> TravelPocketAssistant:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    return TravelPocketAssistant(settings.paths.db_path)


def _prefs(**kwargs: Any) -> _UserPrefs:
    return _UserPrefs(**kwargs)


def _slow_flights(*args: Any, **kwargs: Any) -> list[FlightSearchResult]:
    """Simulates a 0.12s MCP flight search, returns proper result objects."""
    time.sleep(0.12)
    return [
        FlightSearchResult(
            flight_id="f1",
            airline="IndiGo",
            origin="DEL",
            destination="GOI",
            departure="2026-12-20T06:00",
            arrival="2026-12-20T08:30",
            duration_minutes=150,
            stops=0,
            price=4500.0,
            seat_class="economy",
            refundable=True,
        )
    ]


def _slow_hotels(*args: Any, **kwargs: Any) -> list[HotelSearchResult]:
    """Simulates a 0.12s MCP hotel search, returns proper result objects."""
    time.sleep(0.12)
    return [
        HotelSearchResult(
            hotel_id="h1",
            name="Sea View Resort",
            location="Goa",
            stars=4,
            check_in="2026-12-20",
            check_out="2026-12-25",
            price_per_night=5000.0,
            total_price=25000.0,
        )
    ]


# ── Parallel timing test ──────────────────────────────────────────────


class TestParallelMCPCalls:
    def test_parallel_fetch_faster_than_sequential(self):
        """Combined latency of parallel calls should be < sum of individual delays."""
        assistant = _make_assistant()

        with (
            patch.object(assistant, "_search_flights_mcp", side_effect=_slow_flights),
            patch.object(assistant, "_search_hotels_mcp", side_effect=_slow_hotels),
        ):
            start = time.perf_counter()
            assistant._answer_trip_plan(
                origin="DEL",
                destination="GOI",
                check_in="2026-12-20",
                check_out="2026-12-25",
                budget=60000.0,
                top_k=5,
                prefs=_prefs(),
            )
            elapsed = time.perf_counter() - start

        # Sequential would take ≥ 0.24s; parallel finishes in ≤ 0.22s
        assert elapsed < 0.22, (
            f"Expected parallel execution (< 0.22s) but took {elapsed:.3f}s — "
            "calls may be sequential"
        )

    def test_both_mcp_results_used(self):
        """Both flight and hotel search results reach the ranking logic."""
        assistant = _make_assistant()
        calls: list[str] = []

        def _f(*a: Any, **kw: Any) -> list:
            calls.append("flights")
            return _slow_flights(*a, **kw)

        def _h(*a: Any, **kw: Any) -> list:
            calls.append("hotels")
            return _slow_hotels(*a, **kw)

        with (
            patch.object(assistant, "_search_flights_mcp", side_effect=_f),
            patch.object(assistant, "_search_hotels_mcp", side_effect=_h),
        ):
            result = assistant._answer_trip_plan(
                origin="DEL",
                destination="GOI",
                check_in="2026-12-20",
                check_out="2026-12-25",
                budget=60000.0,
                top_k=5,
                prefs=_prefs(),
            )

        assert "flights" in calls
        assert "hotels" in calls
        assert result.get("intent") == "trip_plan"

    def test_flight_failure_falls_back_to_mock(self):
        """When flight MCP raises, mock search is used as fallback."""
        assistant = _make_assistant()

        def _failing_flights(*a: Any, **kw: Any) -> None:
            raise RuntimeError("MCP unavailable")

        with (
            patch.object(assistant, "_search_flights_mcp", side_effect=_failing_flights),
            patch.object(assistant, "_search_hotels_mcp", side_effect=_slow_hotels),
        ):
            result = assistant._answer_trip_plan(
                origin="DEL",
                destination="GOI",
                check_in="2026-12-20",
                check_out="2026-12-25",
                budget=60000.0,
                top_k=5,
                prefs=_prefs(),
            )

        # Should still return a valid payload (fell back to mock flights)
        assert result.get("intent") == "trip_plan"

    def test_hotel_failure_falls_back_to_mock(self):
        """When hotel MCP raises, mock search is used as fallback."""
        assistant = _make_assistant()

        def _failing_hotels(*a: Any, **kw: Any) -> None:
            raise RuntimeError("MCP unavailable")

        with (
            patch.object(assistant, "_search_flights_mcp", side_effect=_slow_flights),
            patch.object(assistant, "_search_hotels_mcp", side_effect=_failing_hotels),
        ):
            result = assistant._answer_trip_plan(
                origin="DEL",
                destination="GOI",
                check_in="2026-12-20",
                check_out="2026-12-25",
                budget=60000.0,
                top_k=5,
                prefs=_prefs(),
            )

        assert result.get("intent") == "trip_plan"

    def test_both_failures_return_empty_recommendations(self):
        """When both MCPs fail, fallback mocks provide data — no crash."""
        assistant = _make_assistant()

        with (
            patch.object(assistant, "_search_flights_mcp", side_effect=RuntimeError("down")),
            patch.object(assistant, "_search_hotels_mcp", side_effect=RuntimeError("down")),
        ):
            result = assistant._answer_trip_plan(
                origin="DEL",
                destination="GOI",
                check_in="2026-12-20",
                check_out="2026-12-25",
                budget=60000.0,
                top_k=5,
                prefs=_prefs(),
            )

        # Should not raise; fallback mock data fills in
        assert "intent" in result
