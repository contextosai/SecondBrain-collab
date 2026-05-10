"""Tests for bounded travel context pack assembly."""

from __future__ import annotations

from brain.config import get_settings
from brain.state import run_migrations
from brain.travel.context_pack import ContextPackBuilder
from brain.travel.knowledge_graph import TravelKnowledgeGraph
from brain.travel.trip_spec import TripSpecTranslator


def test_context_pack_contains_facts_and_candidates():
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    kg = TravelKnowledgeGraph(settings.paths.db_path)
    kg.seed_all()

    translator = TripSpecTranslator()
    spec = translator.translate(
        query="best refundable options for 2 adults under 60000",
        origin="DEL",
        destination="GOI",
        date_start="2026-12-20",
        date_end="2026-12-24",
    )

    builder = ContextPackBuilder(settings.paths.db_path)
    pack = builder.build(spec, max_facts=12, max_candidates=3)
    assert pack["trip_spec_id"] == spec.trip_id
    assert len(pack["facts"]) > 0
    assert len(pack["candidates"]["flights"]) > 0
    assert len(pack["candidates"]["hotels"]) > 0
    assert pack["context_budget"]["candidate_count"] >= 2


def test_context_pack_scopes_candidates_for_flight_intent_without_mock_fallback():
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    kg = TravelKnowledgeGraph(settings.paths.db_path)
    kg.seed_all()

    translator = TripSpecTranslator()
    spec = translator.translate(
        query="show flights from DEL to GOI",
        origin="DEL",
        destination="GOI",
        date_start="2026-12-20",
        date_end="2026-12-24",
    )

    builder = ContextPackBuilder(settings.paths.db_path)
    pack = builder.build(spec, max_facts=12, max_candidates=3, intent_id="flight_search")
    assert pack["candidates"]["flights"] == []
    assert pack["candidates"]["hotels"] == []
    assert pack["context_budget"]["candidate_count"] == 0


def test_context_pack_prefers_runtime_candidates_over_mock_for_flight_intent():
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    translator = TripSpecTranslator()
    spec = translator.translate(
        query="show flights from DEL to GOI",
        origin="DEL",
        destination="GOI",
        date_start="2026-12-20",
    )

    builder = ContextPackBuilder(settings.paths.db_path)
    runtime = {
        "flights": [
            {
                "flight_id": "mcp_1",
                "airline": "IndiGo",
                "stops": 0,
                "duration_minutes": 150,
                "price": 3500,
                "currency": "INR",
                "refundable": False,
                "source": "mcp",
            }
        ]
    }
    pack = builder.build(
        spec,
        max_candidates=3,
        intent_id="flight_search",
        runtime_candidates=runtime,
    )
    assert len(pack["candidates"]["flights"]) == 1
    assert pack["candidates"]["flights"][0]["id"] == "mcp_1"
    assert pack["candidates"]["flights"][0]["source"] == "mcp"
    assert pack["candidates"]["hotels"] == []


def test_context_pack_scopes_candidates_for_hotel_intent_without_mock_fallback():
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    translator = TripSpecTranslator()
    spec = translator.translate(
        query="show hotels in Goa",
        destination="GOI",
        date_start="2026-12-20",
        date_end="2026-12-24",
    )

    builder = ContextPackBuilder(settings.paths.db_path)
    pack = builder.build(spec, max_candidates=3, intent_id="hotel_search")
    assert pack["candidates"]["flights"] == []
    assert pack["candidates"]["hotels"] == []
    assert pack["context_budget"]["candidate_count"] == 0


def test_context_pack_prefers_runtime_candidates_over_mock_for_hotel_intent():
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    translator = TripSpecTranslator()
    spec = translator.translate(
        query="show hotels in Goa",
        destination="GOI",
        date_start="2026-12-20",
        date_end="2026-12-24",
    )

    builder = ContextPackBuilder(settings.paths.db_path)
    runtime = {
        "hotels": [
            {
                "hotel_id": "h_mcp_1",
                "name": "Taj Fort Aguada",
                "stars": 5,
                "total_price": 32000,
                "currency": "INR",
                "refundable": True,
                "source": "mcp",
            }
        ]
    }
    pack = builder.build(
        spec,
        max_candidates=3,
        intent_id="hotel_search",
        runtime_candidates=runtime,
    )
    assert len(pack["candidates"]["hotels"]) == 1
    assert pack["candidates"]["hotels"][0]["id"] == "h_mcp_1"
    assert pack["candidates"]["hotels"][0]["source"] == "mcp"
    assert pack["candidates"]["flights"] == []
