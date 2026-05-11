"""Tests for holistic travel pocket assistant query answering."""

from __future__ import annotations

import json
from concurrent.futures import Future
from typing import Any

import brain.eval.prompt_runtime as prompt_runtime
from brain.config import get_settings
from brain.providers import ProviderResult
from brain.state import EventLog, run_migrations
from brain.travel.assistant import TravelPocketAssistant


class _ImmediateExecutor:
    def submit(self, fn, *args):  # noqa: ANN001
        future: Future[None] = Future()
        future.set_result(fn(*args))
        return future


class MockTravelLLM:
    """Simulates LLM behavior for travel tests."""

    def generate(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], **kwargs: Any
    ) -> ProviderResult:
        prompt = messages[0]["content"]
        text = "{}"

        if "Classify" in prompt:
            # Extract query from prompt
            # Prompt format: ... User Query: "{query}" ...
            try:
                query_part = prompt.split('User Query: "')[1]
                query = query_part.split('"')[0].lower()
            except IndexError:
                query = ""

            intent = "clarification_needed"
            if "midway" in query:
                intent = "midway_stay"
            elif "cancelled" in query:
                intent = "disruption_support"
            elif "hotel" in query:
                intent = "hotel_search"
            elif "plan" in query and "trip" in query:
                intent = "trip_plan"
            elif "flight" in query:
                intent = "flight_search"
            elif "itinerary" in query:
                intent = "itinerary_builder"
            elif "refund" in query or "rules" in query:
                intent = "policy_guidance"

            text = json.dumps({"intent": intent})

        elif "Extract" in prompt:
            try:
                query_part = prompt.split('User Query: "')[1]
                query = query_part.split('"')[0]
            except IndexError:
                query = ""

            data = {}
            if "Gurgaon" in query:
                data["origin"] = "Gurgaon"
            if "Dharamshala" in query:
                data["destination"] = "Dharamshala"
            if "Goa" in query:
                data["destination"] = "Goa"
            if "DEL" in query:
                data["origin"] = "DEL"
            if "GOI" in query:
                data["destination"] = "GOI"
            if "under 20000" in query:
                data["budget_amount"] = 20000
            if "under 12000" in query:
                data["budget_amount"] = 12000
            if "budget 90000" in query or "90000" in query:
                data["budget_amount"] = 90000
            if "3 star" in query:
                data["min_hotel_stars"] = 3
            # Region → city resolution
            if "rajasthan" in query.lower() or "Rajasthan" in query:
                data["destination"] = "Jaipur"
                data["destination_region"] = "Rajasthan"
                data["destination_cities"] = ["Jaipur", "Jodhpur", "Udaipur"]
            if "kerala" in query.lower() or "Kerala" in query:
                data["destination"] = "Kochi"
                data["destination_region"] = "Kerala"
                data["destination_cities"] = ["Kochi", "Munnar", "Alleppey"]
            # Duration extraction
            import re

            days_match = re.search(r"(\d+)\s*day", query.lower())
            if days_match:
                data["duration_days"] = int(days_match.group(1))
            # Hotel style extraction
            for style in ("heritage", "boutique", "resort", "luxury", "palace", "haveli"):
                if style in query.lower():
                    data["hotel_style"] = style
                    break
            # Travelers extraction
            travelers_match = re.search(r"(\d+)\s*(?:people|person|pax)", query.lower())
            if travelers_match:
                data["travelers"] = int(travelers_match.group(1))
            # Budget shorthand (2L = 200000)
            if "2L" in query or "2 lakh" in query.lower() or "under 2L" in query:
                data["budget_amount"] = 200000

            text = json.dumps(data)

        elif "Reply on the FIRST LINE" in prompt:
            if "Grounding context:" in prompt:
                text = "faithful\nSupported by the provided context."
            else:
                text = "relevant\nThe response addresses the request."

        return ProviderResult(text=text)


def _assistant() -> TravelPocketAssistant:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    assistant = TravelPocketAssistant(settings.paths.db_path, event_log=event_log)
    assistant.llm = MockTravelLLM()
    return assistant


def test_answer_query_midway_between_cities():
    assistant = _assistant()
    result = assistant.answer_query(
        query="best hotels midway between Gurgaon and Dharamshala",
        date_start="2026-12-20",
        date_end="2026-12-21",
        max_results=3,
    )
    assert result["intent"] == "midway_stay"
    assert len(result["recommendations"]) > 0
    assert result["recommendations"][0]["stop_city"] in {
        "Chandigarh",
        "Ludhiana",
        "Anandpur Sahib",
        "Una",
    }
    assert "trip_spec" in result
    assert "context_pack" in result
    assert "semantic_layers" in result
    assert "content" in result["semantic_layers"]
    assert "context" in result["semantic_layers"]
    assert "composition" in result["semantic_layers"]
    assert "consideration" in result["semantic_layers"]


def test_answer_query_hotel_search_with_budget():
    assistant = _assistant()
    result = assistant.answer_query(
        query="best 3 star hotels in Goa under 20000",
        date_start="2026-12-20",
        date_end="2026-12-22",
        max_results=4,
    )
    assert result["intent"] == "hotel_search"
    assert len(result["recommendations"]) > 0
    assert all(float(item["total_price"]) <= 20000 for item in result["recommendations"])
    assert result["context_pack"]["candidates"]["flights"] == []
    assert len(result["context_pack"]["candidates"]["hotels"]) > 0


def test_answer_query_trip_plan_when_route_provided():
    assistant = _assistant()
    result = assistant.answer_query(
        query="plan my trip",
        origin="DEL",
        destination="GOI",
        date_start="2026-12-20",
        date_end="2026-12-22",
        budget_amount=90000,
        max_results=3,
    )
    assert result["intent"] == "trip_plan"
    assert len(result["recommendations"]) > 0
    assert "flight" in result["recommendations"][0]
    assert "hotel" in result["recommendations"][0]
    assert result["trip_spec"]["origin"] == "DEL"
    assert result["trip_spec"]["destination"] == "GOI"


def test_answer_query_requires_clarification_without_context():
    assistant = _assistant()
    result = assistant.answer_query(query="help me travel")
    assert result["intent"] == "clarification_needed"
    assert len(result["follow_up_questions"]) >= 2
    assert "trip_spec" in result


def test_answer_query_flight_search_from_query_route():
    assistant = _assistant()
    result = assistant.answer_query(
        query="find best flights from DEL to GOI under 12000",
        date_start="2026-12-20",
        date_end="2026-12-22",
        max_results=3,
    )
    assert result["intent"] == "flight_search"
    assert len(result["recommendations"]) > 0
    assert result["recommendations"][0]["origin"] == "DEL"
    assert result["recommendations"][0]["destination"] == "GOI"
    assert len(result["context_pack"]["candidates"]["flights"]) > 0
    assert result["context_pack"]["candidates"]["hotels"] == []


def test_answer_query_itinerary_builder():
    assistant = _assistant()
    result = assistant.answer_query(
        query="build a 4 day itinerary in Goa",
        date_start="2026-12-20",
        date_end="2026-12-24",
        max_results=4,
    )
    assert result["intent"] == "itinerary_builder"
    assert len(result["recommendations"]) >= 4
    assert result["recommendations"][0]["day"] == 1


def test_answer_query_policy_guidance():
    assistant = _assistant()
    result = assistant.answer_query(query="what are refund and baggage rules")
    assert result["intent"] == "policy_guidance"
    assert len(result["recommendations"]) >= 1


def test_answer_query_disruption_support():
    assistant = _assistant()
    result = assistant.answer_query(query="my flight is cancelled, what should I do")
    assert result["intent"] == "disruption_support"
    assert len(result["recommendations"]) >= 1


def test_assistant_llm_calls_emit_eval_events(monkeypatch, tmp_path):
    monkeypatch.setattr(prompt_runtime, "_JUDGE_EXECUTOR", _ImmediateExecutor())
    db_path = tmp_path / "travel_assistant.db"
    run_migrations(db_path)
    event_log = EventLog(db_path)
    assistant = TravelPocketAssistant(db_path, event_log=event_log)
    assistant.llm = MockTravelLLM()

    assistant.answer_query(
        query="best 3 star hotels in Goa under 20000",
        date_start="2026-12-20",
        date_end="2026-12-22",
        max_results=3,
    )

    events = event_log.list_events(limit=20, event_type="eval.response_relevance")
    prompt_ids = {json.loads(event["inputs_json"])["generation_prompt_id"] for event in events}
    assert "travel.assistant.intent" in prompt_ids
    assert "travel.assistant.entities" in prompt_ids


# ---------------------------------------------------------------------------
# Regression tests: duration_days, region→city, hotel_style
# ---------------------------------------------------------------------------


def test_safe_dates_uses_duration_days():
    """Regression: when user says '10 days' and no end date, compute end = start + 10."""
    from brain.travel.assistant import _safe_dates

    start, end = _safe_dates("2026-04-01", "", duration_days=10)
    assert start == "2026-04-01"
    assert end == "2026-04-11"


def test_safe_dates_explicit_end_overrides_duration():
    """Explicit date_end should take priority over duration_days."""
    from brain.travel.assistant import _safe_dates

    start, end = _safe_dates("2026-04-01", "2026-04-05", duration_days=10)
    assert end == "2026-04-05"


def test_safe_dates_no_duration_no_end():
    """Original behavior: no duration and no end date → start + 1 day."""
    from brain.travel.assistant import _safe_dates

    start, end = _safe_dates("2026-04-01", "")
    assert end == "2026-04-02"


def test_entity_extraction_region_resolves_to_city():
    """Regression: 'rajasthan' should resolve destination to a city, not stay as a state."""
    assistant = _assistant()
    entities = assistant._extract_entities_llm("plan a trip to rajasthan for 10 days")
    assert entities.get("destination") == "Jaipur"
    assert entities.get("destination_region") == "Rajasthan"
    assert "Jaipur" in entities.get("destination_cities", [])


def test_entity_extraction_duration_days():
    """Regression: '10 days' should produce duration_days=10."""
    assistant = _assistant()
    entities = assistant._extract_entities_llm("plan a trip to rajasthan for 10 days")
    assert entities.get("duration_days") == 10


def test_entity_extraction_hotel_style():
    """Regression: 'heritage hotels' should extract hotel_style='heritage'."""
    assistant = _assistant()
    entities = assistant._extract_entities_llm(
        "interested in heritage hotels in rajasthan under 2L for 2 people"
    )
    assert entities.get("hotel_style") == "heritage"


def test_answer_query_rajasthan_dates_correct():
    """End-to-end: '10 days in Rajasthan' should produce 10-day trip spec, not 1-day."""
    assistant = _assistant()
    result = assistant.answer_query(
        query="plan a trip to rajasthan for 10 days under 2L for 2 people",
        date_start="2026-04-01",
    )
    trip_spec = result.get("trip_spec", {})
    dates = trip_spec.get("dates", {})
    assert dates.get("depart") == "2026-04-01"
    assert dates.get("return") == "2026-04-11", (
        f"Expected 10-day trip ending 2026-04-11, got {dates.get('return')}"
    )
    # Destination should be a city, not "Rajasthan"
    assert trip_spec.get("destination") == "Jaipur"
