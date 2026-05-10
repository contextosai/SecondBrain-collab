"""Tests for OTA travel service execution, degradation, determinism, and approvals."""

from __future__ import annotations

from typing import Any

from brain.config import get_settings
from brain.state import EventLog, run_migrations
from brain.travel.ota.adapters import StubSupplierAdapter
from brain.travel.ota.llm_understanding import TravelSemanticUnderstanding
from brain.travel.ota.models import ToolExecution, TravelLob, TripSpec
from brain.travel.ota.service import OTATravelPlannerService
from brain.travel.ota.tool_contracts import SupplierAdapter


class _FailingAdapter(SupplierAdapter):
    def search_offers(
        self, query: str, trip_spec: TripSpec, *, max_results: int = 5
    ) -> ToolExecution:
        _ = (query, trip_spec, max_results)
        return ToolExecution(
            tool_name="search_flights",
            status="unavailable",
            action="search",
            error="timeout",
            handoff_required=True,
        )

    def book_offer(self, offer_id: str, trip_spec: TripSpec) -> ToolExecution:
        _ = (offer_id, trip_spec)
        return ToolExecution(
            tool_name="book_flights", status="unavailable", action="book", handoff_required=True
        )

    def change_booking(self, booking_id: str, change_request: dict[str, Any]) -> ToolExecution:
        _ = (booking_id, change_request)
        return ToolExecution(
            tool_name="change_flights", status="unavailable", action="change", handoff_required=True
        )

    def cancel_booking(self, booking_id: str) -> ToolExecution:
        _ = booking_id
        return ToolExecution(
            tool_name="cancel_flights", status="unavailable", action="cancel", handoff_required=True
        )

    def booking_status(self, booking_id: str) -> ToolExecution:
        _ = booking_id
        return ToolExecution(
            tool_name="status_flights", status="unavailable", action="status", handoff_required=True
        )


class _LLMUnderstandingStub:
    def __init__(self, response: TravelSemanticUnderstanding | None):
        self._response = response
        self.enabled = response is not None

    def understand(
        self,
        query: str,
        *,
        locale: str,
        timezone: str,
    ) -> TravelSemanticUnderstanding | None:
        _ = (query, locale, timezone)
        return self._response


def _stub_adapters() -> dict[TravelLob, SupplierAdapter]:
    return {lob: StubSupplierAdapter(lob) for lob in TravelLob}


def _service(adapters: dict[TravelLob, SupplierAdapter] | None = None) -> OTATravelPlannerService:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    return OTATravelPlannerService(
        settings.paths.db_path,
        event_log=EventLog(settings.paths.db_path),
        adapters=adapters or _stub_adapters(),
        llm_understanding=_LLMUnderstandingStub(None),  # type: ignore[arg-type]
    )


def test_approval_gate_enforced_for_side_effects() -> None:
    svc = _service()
    blocked = svc.plan("book flight from del to goi on 2026-06-10", confirm_side_effects=False)
    assert blocked["approval_required"] is True
    assert blocked["status"] == "approval_required"

    allowed = svc.plan("book flight from del to goi on 2026-06-10", confirm_side_effects=True)
    assert allowed["approval_required"] is False
    assert allowed["status"] == "ok"


def test_deterministic_plan_steps_for_same_input() -> None:
    svc = _service()
    one = svc.plan("compare flights and hotels from del to goi on 2026-07-02")
    two = svc.plan("compare flights and hotels from del to goi on 2026-07-02")
    assert one["trace"]["plan_steps"] == two["trace"]["plan_steps"]


def test_tool_failure_gracefully_degrades_to_handoff() -> None:
    adapters = _stub_adapters()
    adapters[TravelLob.FLIGHTS] = _FailingAdapter()
    svc = _service(adapters=adapters)
    result = svc.plan("find flights from del to goi on 2026-05-20")
    assert result["status"] == "ok"
    assert result["trace"]["tool_calls"]
    first_tool = result["trace"]["tool_calls"][0]
    assert first_tool["status"] in {"error", "unavailable"}


def test_debug_sections_present_when_enabled() -> None:
    svc = _service()
    result = svc.plan("plan package to goa", debug_sections=True)
    assert "Content" in result
    assert "Context" in result
    assert "Composition" in result
    assert "Consideration" in result


def test_trace_includes_prompt_report_and_request_context() -> None:
    svc = _service()
    result = svc.plan("book flight and hotel from del to goi on 2026-09-05")
    trace = result["trace"]
    assert "prompt_report" in trace
    assert "planner" in trace["prompt_report"]
    assert "workers" in trace["prompt_report"]
    assert trace["request_context"]["trusted_metadata"]["schema"] == "secondbrain.travel.inbound.v1"
    assert trace["request_context"]["untrusted_context"][0]["query"]
    assert "[Trusted inbound metadata]" in trace["request_context"]["trusted_metadata_block"]
    assert "[Untrusted user request]" in trace["request_context"]["untrusted_context_block"]


def test_context_budget_blocking() -> None:
    svc = _service()
    query = "book flights and hotels and activities " + ("for goa " * 300)
    result = svc.plan(query, max_prompt_tokens=120)
    assert result["status"] == "blocked"
    assert result["trace"]["outcome"] == "blocked_context_budget"


def test_policy_pipeline_captures_approval_gate_details() -> None:
    svc = _service()
    result = svc.plan("book flight from del to goi on 2026-10-10", confirm_side_effects=False)
    pipeline = result["trace"]["policy_pipeline"]
    assert pipeline
    assert any(step.get("stage") == "approval_gate" for step in pipeline)


def test_service_prefers_semantic_routing_when_available() -> None:
    from brain.travel.ota.models import IntentAction, JourneyStage, RoutingIntent, RoutingResult

    semantic = TravelSemanticUnderstanding(
        routing=RoutingResult(
            intents=[
                RoutingIntent(
                    lob=TravelLob.FLIGHTS,
                    stage=JourneyStage.SHOPPING,
                    action=IntentAction.SEARCH,
                    confidence=0.92,
                    reason="semantic parse",
                )
            ],
            stage=JourneyStage.SHOPPING,
            confidence=0.92,
            clarification_questions=[],
        ),
        slots={
            "origin": "DEL",
            "destination": "GOI",
            "departure_date": "2026-06-10",
            "trip_type": "roundtrip",
            "refundable_preferred": True,
        },
        provider_name="fake:test",
        raw={},
    )
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    svc = OTATravelPlannerService(
        settings.paths.db_path,
        event_log=EventLog(settings.paths.db_path),
        adapters=_stub_adapters(),
        llm_understanding=_LLMUnderstandingStub(semantic),  # type: ignore[arg-type]
    )
    result = svc.plan("find refundable return flights from del to goi")
    assert result["journey_stage"] == "shopping_compare"
    assert result["trace"]["routing_source"] == "llm_semantic"
    assert result["intents"][0]["lob"] == "flights"
    assert result["intents"][0]["action"] == "search"
    assert result["trip_spec"]["trip_type"] == "roundtrip"
    assert result["trip_spec"]["preferences"]["refundable_preferred"] is True


def test_service_falls_back_when_semantic_route_stage_looks_wrong() -> None:
    from brain.travel.ota.models import IntentAction, JourneyStage, RoutingIntent, RoutingResult

    semantic = TravelSemanticUnderstanding(
        routing=RoutingResult(
            intents=[
                RoutingIntent(
                    lob=TravelLob.FLIGHTS,
                    stage=JourneyStage.POST_BOOKING,
                    action=IntentAction.STATUS,
                    confidence=0.91,
                    reason="semantic parse",
                )
            ],
            stage=JourneyStage.POST_BOOKING,
            confidence=0.91,
            clarification_questions=[
                "Could you please provide the booking reference or ticket number?"
            ],
        ),
        slots={
            "origin": "DEL",
            "destination": "DHM",
        },
        provider_name="fake:test",
        raw={},
    )
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    svc = OTATravelPlannerService(
        settings.paths.db_path,
        event_log=EventLog(settings.paths.db_path),
        adapters=_stub_adapters(),
        llm_understanding=_LLMUnderstandingStub(semantic),  # type: ignore[arg-type]
    )

    result = svc.plan("this should have been Del(Delhi) to Dhm(Dharamshala)")

    assert result["journey_stage"] == "shopping_compare"
    assert result["trace"]["routing_source"] == "heuristic_router_guardrail"
    assert result["intents"][0]["lob"] == "flights"
    assert not any("booking reference" in q.lower() for q in result["follow_up_questions"])
