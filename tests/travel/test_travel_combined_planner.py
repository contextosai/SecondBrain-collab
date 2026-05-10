"""Tests for unified travel planner service (OTA + cognitive)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from brain.travel.combined_planner import CombinedTravelPlannerService


class _StubOTAService:
    def __init__(self, payload: dict[str, Any]):
        self.payload = payload

    def plan(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        _ = (args, kwargs)
        return dict(self.payload)


class _StubPocketAssistant:
    def __init__(self, payload: dict[str, Any] | None = None, *, fail: bool = False):
        self.payload = payload or {}
        self.fail = fail

    def answer_cognitive(self, **kwargs: Any) -> dict[str, Any]:
        _ = kwargs
        if self.fail:
            raise RuntimeError("cognitive unavailable")
        return dict(self.payload)


def _base_ota_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "run_id": "travel_ota_test",
        "status": "ok",
        "summary": "Base OTA summary.",
        "journey_stage": "shopping_compare",
        "intents": [{"lob": "flights", "stage": "shopping_compare", "action": "search"}],
        "compare_sets": [],
        "follow_up_questions": ["ota-question"],
        "approval_required": False,
        "warnings": [],
        "trace": {"run_id": "travel_ota_test"},
    }
    payload.update(overrides)
    return payload


def test_combined_planner_auto_runs_cognitive_for_inspiration() -> None:
    ota = _StubOTAService(_base_ota_payload(journey_stage="inspiration_planning"))
    pocket = _StubPocketAssistant(
        {
            "summary": "Agentic summary",
            "intent": "destination_discovery",
            "confidence": 0.82,
            "recommendations": [{"name": "Goa"}],
            "follow_up_questions": ["agentic-question"],
            "cognitive_trace": {"trace_id": "c1", "iterations": 2, "phases": []},
        }
    )
    service = CombinedTravelPlannerService(
        Path("/tmp/events.db"),
        ota_service=ota,  # type: ignore[arg-type]
        pocket_assistant=pocket,  # type: ignore[arg-type]
    )
    result = service.plan("suggest a weekend plan")
    assert result["planner"]["engine"] == "combined"
    assert result["planner"]["agentic_executed"] is True
    assert "agentic" in result
    assert "agentic-question" in result["follow_up_questions"]
    assert result["trace"]["agentic"]["executed"] is True


def test_combined_planner_auto_skips_when_approval_pending() -> None:
    ota = _StubOTAService(_base_ota_payload(status="approval_required", approval_required=True))
    pocket = _StubPocketAssistant({"summary": "should not run"})
    service = CombinedTravelPlannerService(
        Path("/tmp/events.db"),
        ota_service=ota,  # type: ignore[arg-type]
        pocket_assistant=pocket,  # type: ignore[arg-type]
    )
    result = service.plan("book flight", agentic_mode="auto")
    assert result["planner"]["agentic_executed"] is False
    assert result["planner"]["agentic_reason"] == "approval_pending"
    assert "agentic" not in result


def test_combined_planner_force_runs_even_without_signal() -> None:
    ota = _StubOTAService(_base_ota_payload(journey_stage="booking_payment"))
    pocket = _StubPocketAssistant(
        {
            "summary": "forced",
            "intent": "trip_plan",
            "confidence": 0.9,
            "recommendations": [],
            "follow_up_questions": [],
            "cognitive_trace": {},
        }
    )
    service = CombinedTravelPlannerService(
        Path("/tmp/events.db"),
        ota_service=ota,  # type: ignore[arg-type]
        pocket_assistant=pocket,  # type: ignore[arg-type]
    )
    result = service.plan("book flight", agentic_mode="force")
    assert result["planner"]["agentic_executed"] is True
    assert result["trace"]["agentic"]["reason"] == "mode_force"


def test_combined_planner_cognitive_failure_degrades_gracefully() -> None:
    ota = _StubOTAService(_base_ota_payload(journey_stage="inspiration_planning"))
    pocket = _StubPocketAssistant(fail=True)
    service = CombinedTravelPlannerService(
        Path("/tmp/events.db"),
        ota_service=ota,  # type: ignore[arg-type]
        pocket_assistant=pocket,  # type: ignore[arg-type]
    )
    result = service.plan("plan me a trip", agentic_mode="auto")
    assert result["planner"]["agentic_executed"] is False
    assert any("Agentic cognitive synthesis unavailable" in item for item in result["warnings"])
