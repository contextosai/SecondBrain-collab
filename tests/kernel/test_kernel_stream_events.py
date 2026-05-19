"""Tests for the streamed-event taxonomy and StreamReducer."""

from __future__ import annotations

from brain.kernel.stream_events import (
    AgentSwitchedEvent,
    GuardrailTrippedEvent,
    HandoffEvent,
    RawDeltaEvent,
    RunCompletedEvent,
    RunItemEvent,
    StreamReducer,
    ToolEndedEvent,
    ToolStartedEvent,
)


def test_text_deltas_accumulate():
    r = StreamReducer()
    r.apply(RawDeltaEvent(data="hello"))
    r.apply(RawDeltaEvent(data=" "))
    r.apply(RawDeltaEvent(data="world"))
    assert r.text == "hello world"
    assert r.thinking == ""
    assert r.events_seen == 3


def test_thinking_deltas_kept_separate_from_text():
    r = StreamReducer()
    r.apply(RawDeltaEvent(data="think...", delta_type="thinking"))
    r.apply(RawDeltaEvent(data="answer"))
    assert r.thinking == "think..."
    assert r.text == "answer"


def test_agent_switch_updates_current_agent():
    r = StreamReducer()
    assert r.current_agent is None
    r.apply(AgentSwitchedEvent(new_agent="triage"))
    assert r.current_agent == "triage"
    r.apply(AgentSwitchedEvent(new_agent="billing", previous_agent="triage"))
    assert r.current_agent == "billing"


def test_tool_call_lifecycle_with_call_id():
    r = StreamReducer()
    r.apply(
        ToolStartedEvent(agent_name="a", tool_name="search", tool_args={"q": "x"}, call_id="c1")
    )
    assert r.pending_tool_calls["c1"].tool_name == "search"
    assert r.tool_calls == []
    r.apply(
        ToolEndedEvent(agent_name="a", tool_name="search", result="hit", success=True, call_id="c1")
    )
    assert r.pending_tool_calls == {}
    assert len(r.tool_calls) == 1
    call = r.tool_calls[0]
    assert call.tool_name == "search"
    assert call.tool_args == {"q": "x"}
    assert call.result == "hit"
    assert call.success is True


def test_tool_call_without_call_id_still_recorded():
    r = StreamReducer()
    r.apply(ToolStartedEvent(agent_name="a", tool_name="t", tool_args={}))
    r.apply(ToolEndedEvent(agent_name="a", tool_name="t", result="r", success=True))
    assert len(r.tool_calls) == 1
    assert r.tool_calls[0].result == "r"


def test_handoff_updates_current_agent_and_logs():
    r = StreamReducer()
    r.apply(AgentSwitchedEvent(new_agent="triage"))
    r.apply(HandoffEvent(from_agent="triage", to_agent="refunds"))
    assert r.current_agent == "refunds"
    assert r.handoffs == [("triage", "refunds")]


def test_guardrail_trip_recorded():
    r = StreamReducer()
    ev = GuardrailTrippedEvent(
        agent_name="a", guardrail_name="deny_pii", stage="output", output_info={"hits": 1}
    )
    r.apply(ev)
    assert r.guardrail_trips == [ev]


def test_run_completed_sets_terminal_state():
    r = StreamReducer()
    r.apply(RunCompletedEvent(agent_name="a", final_output={"ok": True}))
    assert r.completed is True
    assert r.final_output == {"ok": True}
    assert r.error is None


def test_run_completed_with_error():
    r = StreamReducer()
    r.apply(RunCompletedEvent(agent_name="a", error="boom"))
    assert r.completed is True
    assert r.error == "boom"


def test_run_item_event_does_not_affect_snapshot():
    r = StreamReducer()
    r.apply(RunItemEvent(name="tool_call_requested", item={"x": 1}))
    assert r.text == ""
    assert r.events_seen == 1
