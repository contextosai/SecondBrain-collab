"""Replay-safe redaction for exported chat agent traces."""

from __future__ import annotations

from hashlib import sha256

from brain.agent_harness import AgentRunTraceStore
from brain.chat.agent_traces import record_chat_turn_trace
from brain.chat.session_store import SessionStore
from brain.state import EventLog


def test_record_chat_turn_trace_redacts_text_payloads(tmp_path):
    event_log = EventLog(tmp_path / "runtime.db")
    session_store = SessionStore(event_log)
    session_store.create("s-redact", provider="local", model="model", web_mode="off")
    session_store.append_event("s-redact", "turn_start", {"turn_id": "turn-redact"})
    session_store.append_event(
        "s-redact",
        "thinking",
        {"turn_id": "turn-redact", "text": "private thinking"},
    )
    session_store.append_event(
        "s-redact",
        "completed",
        {
            "turn_id": "turn-redact",
            "text": "private answer",
            "input_tokens": 3,
            "output_tokens": 2,
        },
    )

    trace_id = record_chat_turn_trace(
        state_dir=tmp_path / "state",
        session_store=session_store,
        session_id="s-redact",
        turn_id="turn-redact",
        message="user goal",
        provider="local",
        model_name="model",
        profile_name="default",
        status="completed",
        completed_payload={
            "text": "private answer",
            "input_tokens": 3,
            "output_tokens": 2,
        },
    )

    trace = AgentRunTraceStore(tmp_path / "state").get(trace_id)
    assert trace is not None
    assert trace.verification_plan is not None
    assert trace.verification_result is not None
    assert trace.task_run is not None
    assert trace.task_run.verification_result is not None
    assert trace.verification_result.status.value == "pass"
    events = {event.event_type: event for event in trace.events}
    thinking = events["chat.thinking"]
    completed = events["chat.completed"]
    assert "text" not in thinking.payload
    assert thinking.payload["raw_text_included"] is False
    assert thinking.payload["text_sha256"] == sha256(b"private thinking").hexdigest()
    assert thinking.summary == "thinking text redacted"
    assert "text" not in completed.payload
    assert completed.payload["raw_text_included"] is False
    assert completed.payload["text_sha256"] == sha256(b"private answer").hexdigest()
