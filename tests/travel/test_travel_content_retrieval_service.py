"""Tests for travel content retrieval skeleton service."""

from __future__ import annotations

from brain.config import get_settings
from brain.state import run_migrations
from brain.travel.content_retrieval import TravelContentRetrievalService
from brain.travel.knowledge_graph import TravelKnowledgeGraph
from brain.travel.trip_spec import TripSpecTranslator


def test_content_retrieval_returns_evidence_bundle():
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    kg = TravelKnowledgeGraph(settings.paths.db_path)
    kg.seed_all()
    translator = TripSpecTranslator()
    spec = translator.translate(
        query="plan DEL to GOI refundable only under 55000",
        origin="DEL",
        destination="GOI",
        date_start="2026-03-12",
        date_end="2026-03-16",
        budget_amount=55000,
    )

    svc = TravelContentRetrievalService(settings.paths.db_path)
    bundle = svc.retrieve(trip_spec=spec, intent_id="trip_plan", top_k=3)
    payload = bundle.to_dict()
    assert payload["confidence"] > 0.5
    assert isinstance(payload["entities"], list)
    assert isinstance(payload["facts"], list)
    assert "freshness" in payload
