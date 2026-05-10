"""Tests for platform-level turn runtime contracts."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from brain.contracts.turn_runtime import (
    ChannelVariant,
    Completeness,
    ContextPack,
    DomainResult,
    ExecutionMode,
    Lane,
    LifecycleStage,
    Modality,
    Producer,
    ProducerType,
    ResponseMode,
    ResponsePlan,
    ResultState,
    RouteMode,
    Synthesis,
    TraceContext,
    TurnClassification,
    TurnPlan,
    TurnType,
)


def test_turn_plan_minimal_round_trip() -> None:
    plan = TurnPlan(
        session_id="sess_1",
        classification=TurnClassification(
            turn_type=TurnType.SIMPLE,
            journey_stage=LifecycleStage.COMPARE,
            modality=Modality.CHAT,
        ),
        execution_mode=ExecutionMode(lane=Lane.PLANNING, route_mode=RouteMode.DIRECT),
    )
    dumped = plan.model_dump(mode="json")
    restored = TurnPlan.model_validate(dumped)
    assert restored.contract == "TurnPlan"
    assert restored.execution_mode.lane == Lane.PLANNING


def test_context_pack_requires_session_id() -> None:
    with pytest.raises(ValidationError):
        ContextPack()  # type: ignore[call-arg]


def test_domain_result_freezes_result_state_enum() -> None:
    result = DomainResult(
        request_id="req_1",
        producer=Producer(
            domain="travel", capability="travel.search", producer_type=ProducerType.WORKFLOW
        ),
        status={"state": ResultState.NEEDS_CLARIFICATION, "confidence": 0.6, "retryable": False},
    )
    assert result.status.state == ResultState.NEEDS_CLARIFICATION


def test_response_plan_supports_render_safe_synthesis() -> None:
    plan = ResponsePlan(
        request_id="req_1",
        synthesis=Synthesis(
            mode=ResponseMode.SINGLE_DOMAIN, confidence=0.8, completeness=Completeness.COMPLETE
        ),
        rendering={"channel_variant": ChannelVariant.RICH_CHAT, "tts_safe": True},
        trace=TraceContext(trace_id="trace_1", span_id="span_1"),
    )
    assert plan.response_plan_id.startswith("resp_")
    assert plan.rendering.channel_variant == ChannelVariant.RICH_CHAT


def test_turn_plan_rejects_invalid_route_mode() -> None:
    with pytest.raises(ValidationError):
        TurnPlan(
            session_id="sess_1",
            classification=TurnClassification(turn_type=TurnType.SIMPLE),
            execution_mode={"lane": "planning", "route_mode": "invalid_mode"},
        )
