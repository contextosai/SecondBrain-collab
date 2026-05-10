"""Tests for travel intent catalog configuration."""

from __future__ import annotations

from brain.travel.intent_catalog import (
    TRAVEL_INTENT_CATALOG,
    get_travel_intent,
    list_travel_intents,
)


def test_travel_intent_catalog_has_core_intents():
    ids = {item.intent_id for item in TRAVEL_INTENT_CATALOG}
    assert "trip_plan" in ids
    assert "hotel_search" in ids
    assert "flight_search" in ids
    assert "midway_stay" in ids
    assert "policy_guidance" in ids
    assert "disruption_support" in ids


def test_list_travel_intents_has_details():
    rows = list_travel_intents()
    assert len(rows) >= 10
    first = rows[0]
    assert "intent_id" in first
    assert "description" in first
    assert "required_slots" in first
    assert "risk_tier" in first


def test_get_travel_intent_fallback():
    item = get_travel_intent("does_not_exist")
    assert item.intent_id == "clarification_needed"
