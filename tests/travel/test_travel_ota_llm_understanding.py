"""Tests for optional LLM-first travel understanding."""

from __future__ import annotations

import json

from brain.providers.base import ProviderResult
from brain.travel.ota.llm_understanding import TravelLLMUnderstandingEngine
from brain.travel.ota.models import IntentAction, JourneyStage, TravelLob


class _FakeProvider:
    def __init__(self, responses: list[str]):
        self._responses = list(responses)
        self.name = "fake:test"

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        _ = (messages, tools, tool_choice, stream, timeout_s)
        if self._responses:
            text = self._responses.pop(0)
        else:
            text = "{}"
        return ProviderResult(text=text)


class _SimpleProvider:
    def __init__(self, responses: list[str]):
        self._responses = list(responses)
        self.name = "simple:test"

    def generate(self, messages, tools):
        _ = (messages, tools)
        return ProviderResult(text=self._responses.pop(0))


def test_llm_understanding_parses_valid_payload() -> None:
    payload = {
        "stage": "shopping_compare",
        "intents": [
            {
                "lob": "flights",
                "action": "search",
                "confidence": 0.87,
                "reason": "User asks for flight options",
            }
        ],
        "confidence": 0.83,
        "clarification_questions": ["What are your travel dates?"],
        "slots": {
            "origin": "Gurgaon",
            "destination": "Dharamshala",
            "departure_date": "2026-01-10",
            "trip_type": "oneway",
        },
    }
    engine = TravelLLMUnderstandingEngine(provider=_FakeProvider([json.dumps(payload)]), mode="on")

    result = engine.understand(
        "plan my travel from gurgaon to dharamshala",
        locale="en-IN",
        timezone="Asia/Kolkata",
    )

    assert result is not None
    assert result.routing.stage == JourneyStage.SHOPPING
    assert result.routing.intents[0].lob == TravelLob.FLIGHTS
    assert result.routing.intents[0].action == IntentAction.SEARCH
    assert result.slots["origin"] == "Gurgaon"
    assert result.slots["destination"] == "Dharamshala"


def test_llm_understanding_retries_after_unparseable_response() -> None:
    payload = {
        "stage": "booking_payment",
        "intents": [{"lob": "hotels", "action": "book", "confidence": 0.9}],
        "slots": {"destination": "Goa", "departure_date": "2026-03-11"},
    }
    engine = TravelLLMUnderstandingEngine(
        provider=_FakeProvider(["not-json", json.dumps(payload)]),
        mode="on",
        max_retries=2,
    )

    result = engine.understand("book a hotel in goa", locale="en-IN", timezone="Asia/Kolkata")
    assert result is not None
    assert result.routing.stage == JourneyStage.BOOKING
    assert result.routing.intents[0].lob == TravelLob.HOTELS
    assert result.routing.intents[0].action == IntentAction.BOOK


def test_llm_understanding_auto_mode_disables_without_api_keys(monkeypatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("SB_TRAVEL_LLM_UNDERSTANDING", "auto")

    engine = TravelLLMUnderstandingEngine()
    assert engine.enabled is False


def test_llm_understanding_accepts_simple_provider_signature() -> None:
    payload = {
        "stage": "shopping_compare",
        "intents": [{"lob": "flights", "action": "search", "confidence": 0.75}],
        "slots": {"origin": "DEL", "destination": "GOI"},
    }
    engine = TravelLLMUnderstandingEngine(
        provider=_SimpleProvider([json.dumps(payload)]),
        mode="on",
    )

    result = engine.understand(
        "find flights from del to goi",
        locale="en-IN",
        timezone="Asia/Kolkata",
    )

    assert result is not None
    assert result.routing.intents[0].lob == TravelLob.FLIGHTS
