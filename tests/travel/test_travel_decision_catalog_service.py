"""Tests for travel decision catalog skeleton service."""

from __future__ import annotations

from brain.config import get_settings
from brain.state import EventLog, run_migrations
from brain.travel.decision_catalog import TravelDecisionCatalogService


def test_decision_catalog_rank_and_record():
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    svc = TravelDecisionCatalogService(
        settings.paths.db_path, event_log=EventLog(settings.paths.db_path)
    )
    record = svc.rank_and_record(
        decision_type="hotel_ranking",
        intent_id="hotel_search",
        context_features=["budget=50000", "family=true"],
        candidates=[
            {"candidate_id": "h1", "overall_score": 0.7, "price_total": 20000},
            {"candidate_id": "h2", "overall_score": 0.9, "price_total": 25000},
        ],
        constraints_applied=["budget_cap"],
        experiment={"name": "ranker_v1", "bucket": "A"},
        top_k=1,
    )
    payload = record.to_dict()
    assert payload["chosen"] == ["h2"]
    rows = svc.list(decision_type="hotel_ranking")
    assert len(rows) >= 1
