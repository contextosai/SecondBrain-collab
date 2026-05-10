"""Tests for travel context compiler skeleton service."""

from __future__ import annotations

from brain.config import get_settings
from brain.state import run_migrations
from brain.travel.context_compiler import TravelContextCompiler


def test_context_compiler_returns_expected_shape():
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    compiler = TravelContextCompiler(settings.paths.db_path)
    pack = compiler.compile(
        user_id="default",
        session_id="sess_123",
        request_text="plan 4 day Goa trip from DEL under 60000",
        intent_hint="trip_plan",
        origin="DEL",
        destination="GOI",
        date_start="2026-03-12",
        date_end="2026-03-16",
        budget_amount=60000,
        min_hotel_stars=3,
        retrieval_context={"facts": []},
    )
    payload = pack.to_dict()
    assert payload["user"]["user_id"] == "default"
    assert payload["real_time"]["intent"] == "trip_plan"
    assert "embeddings" in payload["user"]
    assert "trip_spec" in payload
