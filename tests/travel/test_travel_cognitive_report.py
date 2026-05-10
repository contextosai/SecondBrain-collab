"""Tests for TravelPocketAssistant._to_turn_report() and wrap_agent_response()."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock, patch


from brain.travel.turn_report import (
    CompositionBlock,
    TurnReport,
)
from brain.agent.turn_report_adapter import wrap_agent_response


# ── Minimal CognitiveResult / CognitiveTrace stubs ────────────────────


@dataclass
class _FakePhase:
    phase: str
    duration_ms: int = 0
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"phase": self.phase, "duration_ms": self.duration_ms, "data": self.data}


@dataclass
class _FakeTrace:
    phases: list[_FakePhase] = field(default_factory=list)
    trace_id: str = "trace-001"


@dataclass
class _FakeCognitiveResult:
    intent: str = "trip_plan"
    summary: str = "Here is your trip plan."
    recommendations: list[dict[str, Any]] = field(default_factory=list)
    confidence: float = 0.85
    follow_up_questions: list[str] = field(default_factory=list)
    applied_preferences: dict[str, Any] = field(default_factory=dict)
    cognitive_trace: _FakeTrace | None = None
    sub_agent_outputs: dict[str, dict[str, Any]] = field(default_factory=dict)


# ── _to_turn_report ───────────────────────────────────────────────────


def _make_assistant_stub():
    """Return a minimal object that has _to_turn_report bound."""
    from brain.travel.assistant import TravelPocketAssistant

    # We can't easily instantiate the real assistant without DB, so we call
    # the unbound method directly.
    return TravelPocketAssistant._to_turn_report


def test_to_turn_report_populates_basic_fields():
    from brain.travel.assistant import TravelPocketAssistant

    result = _FakeCognitiveResult(
        summary="Great trip plan.",
        intent="trip_plan",
        confidence=0.9,
        follow_up_questions=["Need visa?"],
        applied_preferences={"direct_flights_only": False},
    )
    # Call unbound, pass a dummy self
    dummy_self = MagicMock()
    report: TurnReport = TravelPocketAssistant._to_turn_report(
        dummy_self,
        result,
        run_id="run-42",
        latency_ms=123,
    )
    assert report.final_answer == "Great trip plan."
    assert report.intent == "trip_plan"
    assert report.confidence == 0.9
    assert report.follow_up_questions == ["Need visa?"]
    assert report.meta["run_id"] == "run-42"
    assert report.meta["latency_ms"] == 123


def test_to_turn_report_composition_from_trace():
    from brain.travel.assistant import TravelPocketAssistant

    plan_phase = _FakePhase(phase="plan", data={"execution_plan": {"steps": ["search"]}})
    think_phase = _FakePhase(phase="think")
    trace = _FakeTrace(phases=[think_phase, plan_phase])
    result = _FakeCognitiveResult(cognitive_trace=trace)

    dummy_self = MagicMock()
    report = TravelPocketAssistant._to_turn_report(dummy_self, result)

    assert report.composition is not None
    assert isinstance(report.composition, CompositionBlock)
    assert report.composition.plan == {"steps": ["search"]}
    assert len(report.composition.phases) == 2
    assert report.composition.phases[0]["phase"] == "think"
    assert report.composition.phases[1]["phase"] == "plan"


def test_to_turn_report_no_trace_gives_none_composition():
    from brain.travel.assistant import TravelPocketAssistant

    result = _FakeCognitiveResult(cognitive_trace=None)
    dummy_self = MagicMock()
    report = TravelPocketAssistant._to_turn_report(dummy_self, result)
    assert report.composition is None


def test_to_turn_report_consideration_from_prefs():
    from brain.travel.assistant import TravelPocketAssistant

    result = _FakeCognitiveResult(applied_preferences={"seat_class": "business"})
    dummy_self = MagicMock()
    report = TravelPocketAssistant._to_turn_report(
        dummy_self, result, decision_records=[{"decision_id": "dr-1"}]
    )
    assert report.consideration is not None
    assert report.consideration.applied_preferences["seat_class"] == "business"
    assert report.consideration.decisions == [{"decision_id": "dr-1"}]


def test_to_turn_report_content_bundle_wired():
    from brain.travel.assistant import TravelPocketAssistant

    fake_bundle = MagicMock()
    fake_bundle.to_dict.return_value = {"entities": ["Goa"], "facts": []}

    result = _FakeCognitiveResult()
    dummy_self = MagicMock()
    report = TravelPocketAssistant._to_turn_report(dummy_self, result, content_bundle=fake_bundle)
    assert report.content == {"entities": ["Goa"], "facts": []}


def test_to_turn_report_context_wired():
    from brain.travel.assistant import TravelPocketAssistant

    fake_ctx = MagicMock()
    fake_ctx.to_dict.return_value = {"user": {"id": "default"}}

    result = _FakeCognitiveResult()
    dummy_self = MagicMock()
    report = TravelPocketAssistant._to_turn_report(dummy_self, result, compiled_ctx=fake_ctx)
    assert report.context == {"user": {"id": "default"}}


def test_to_turn_report_builds_tool_trace_from_sub_agents():
    from brain.travel.assistant import TravelPocketAssistant

    plan_phase = _FakePhase(phase="plan", data={"execution_plan": {"steps": ["search"]}})
    trace = _FakeTrace(phases=[plan_phase])
    result = _FakeCognitiveResult(
        cognitive_trace=trace,
        sub_agent_outputs={
            "flight_researcher": {
                "status": "ok",
                "confidence": 0.9,
                "data": {
                    "source": "flights_mcp",
                    "flights": [{"flight_id": "f1"}, {"flight_id": "f2"}],
                },
            }
        },
    )
    dummy_self = MagicMock()
    report = TravelPocketAssistant._to_turn_report(dummy_self, result)
    assert report.composition is not None
    assert len(report.composition.tool_trace) == 1
    first = report.composition.tool_trace[0]
    assert first.tool == "flights_mcp.search_flights"
    assert first.ok is True
    assert first.output is not None
    assert first.output.get("result_count") == 2


def test_to_turn_report_includes_mcp_endpoint_status_when_requested():
    from brain.travel.assistant import TravelPocketAssistant

    result = _FakeCognitiveResult(cognitive_trace=None)
    dummy_self = MagicMock()
    dummy_self._build_tool_trace = TravelPocketAssistant._build_tool_trace
    dummy_self._infer_tool_name = TravelPocketAssistant._infer_tool_name

    with patch("brain.travel.flights_mcp.FlightsMCPClient.from_config") as flights_from_config:
        with patch("brain.travel.hotels_mcp.HotelsMCPClient.from_config") as hotels_from_config:
            flights_client = MagicMock()
            flights_client._base_url = "http://flights.test/mcp/"
            flights_client.is_available.return_value = True
            hotels_client = MagicMock()
            hotels_client._base_url = "http://hotels.test/mcp/"
            hotels_client.is_available.return_value = False
            flights_from_config.return_value = flights_client
            hotels_from_config.return_value = hotels_client

            report = TravelPocketAssistant._to_turn_report(
                dummy_self,
                result,
                include_runtime_diagnostics=True,
            )

    assert report.composition is not None
    rows = report.composition.verifier
    assert any(item.get("service") == "flights" for item in rows)
    assert any(item.get("service") == "hotels" for item in rows)
    flights_row = next(item for item in rows if item.get("service") == "flights")
    hotels_row = next(item for item in rows if item.get("service") == "hotels")
    assert flights_row["endpoint"] == "http://flights.test/mcp/"
    assert flights_row["available"] is True
    assert hotels_row["endpoint"] == "http://hotels.test/mcp/"
    assert hotels_row["available"] is False


def test_to_turn_report_runtime_diag_scopes_to_flights_for_flight_intent():
    from brain.travel.assistant import TravelPocketAssistant

    result = _FakeCognitiveResult(
        intent="flight_search",
        cognitive_trace=None,
        sub_agent_outputs={
            "flight_researcher": {
                "status": "ok",
                "confidence": 0.9,
                "data": {"source": "flights_mcp", "flights": [{"flight_id": "f1"}]},
            }
        },
    )
    dummy_self = MagicMock()
    dummy_self._build_tool_trace = TravelPocketAssistant._build_tool_trace
    dummy_self._infer_tool_name = TravelPocketAssistant._infer_tool_name

    with patch("brain.travel.flights_mcp.FlightsMCPClient.from_config") as flights_from_config:
        with patch("brain.travel.hotels_mcp.HotelsMCPClient.from_config") as hotels_from_config:
            flights_client = MagicMock()
            flights_client._base_url = "http://flights.test/mcp/"
            flights_client.is_available.return_value = True
            flights_from_config.return_value = flights_client

            report = TravelPocketAssistant._to_turn_report(
                dummy_self,
                result,
                include_runtime_diagnostics=True,
            )

    assert report.composition is not None
    rows = report.composition.verifier
    assert len(rows) == 1
    assert rows[0]["service"] == "flights"
    assert rows[0]["endpoint"] == "http://flights.test/mcp/"
    assert rows[0]["available"] is True
    hotels_from_config.assert_not_called()


def test_to_turn_report_no_content_bundle_gives_none():
    from brain.travel.assistant import TravelPocketAssistant

    result = _FakeCognitiveResult()
    dummy_self = MagicMock()
    report = TravelPocketAssistant._to_turn_report(dummy_self, result)
    assert report.content is None
    assert report.context is None


# ── wrap_agent_response ───────────────────────────────────────────────


def test_wrap_agent_response_minimal():
    report = wrap_agent_response("Hello from agent.")
    assert report.final_answer == "Hello from agent."
    assert report.composition is None
    assert report.consideration is None
    assert report.meta == {"run_id": ""}


def test_wrap_agent_response_with_tool_calls():
    calls = [
        {"tool": "search", "input": {"q": "flights"}},
        {"tool": "rank", "input": {"n": 5}, "ok": True},
    ]
    report = wrap_agent_response("Done.", tool_calls=calls)
    assert report.composition is not None
    assert len(report.composition.tool_trace) == 2
    assert report.composition.tool_trace[0].tool == "search"


def test_wrap_agent_response_with_decisions():
    decisions = [{"decision_id": "d1", "chosen": ["IndiGo"]}]
    report = wrap_agent_response("Done.", decisions=decisions)
    assert report.consideration is not None
    assert report.consideration.decisions == decisions


def test_wrap_agent_response_run_id():
    report = wrap_agent_response("X", run_id="run-xyz")
    assert report.meta["run_id"] == "run-xyz"


def test_wrap_agent_response_to_dict():
    report = wrap_agent_response("Hello", run_id="r1")
    d = report.to_dict()
    assert d["final_answer"] == "Hello"
    assert d["meta"]["run_id"] == "r1"
    assert "composition" not in d  # None → not included
