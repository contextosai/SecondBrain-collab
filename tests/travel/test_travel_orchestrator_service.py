"""Tests for travel orchestrator skeleton service."""

from __future__ import annotations

from brain.travel.orchestrator import TravelOrchestratorService


def test_orchestrator_plan_and_execute_read_only_intent():
    svc = TravelOrchestratorService()
    plan = svc.plan(
        intent_id="hotel_search",
        context_pack={"quality": {"confidence": 0.8}},
        content_bundle={"confidence": 0.7},
    )
    payload = plan.to_dict()
    assert payload["intent_id"] == "hotel_search"
    assert len(payload["steps"]) >= 1
    report = svc.execute(plan=plan, allow_side_effects=False)
    assert report.status in {"completed", "blocked"}


def test_orchestrator_blocks_booking_without_confirmation():
    svc = TravelOrchestratorService()
    plan = svc.plan(
        intent_id="booking_assistance",
        context_pack={"quality": {"confidence": 0.9}},
        content_bundle={"confidence": 0.9},
    )
    report = svc.execute(plan=plan, allow_side_effects=False)
    assert report.status == "blocked"
    assert len(report.blocked_steps) >= 1
