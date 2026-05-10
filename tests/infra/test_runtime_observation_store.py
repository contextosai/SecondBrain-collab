from __future__ import annotations

from brain.obs import RuntimeObservationStore
from brain.state import EventLog


def test_runtime_observation_store_round_trips_and_summarizes_provider_health(test_env) -> None:
    event_log = EventLog(test_env["state"])
    store = RuntimeObservationStore(event_log)

    store.emit_event(
        surface="chat_repl",
        event_type="turn.started",
        session_id="sess-1",
        turn_id="turn-1",
        provider="openai",
        model="gpt-5-mini",
        payload={"message_length": 42},
    )
    store.emit_event(
        surface="chat_repl",
        event_type="turn.fallback",
        status="degraded",
        session_id="sess-1",
        turn_id="turn-1",
        provider="anthropic",
        model="claude-sonnet",
        payload={"fallback_provider": "openai", "reason": "rate_limit"},
        metrics={"latency_ms": 1100},
    )
    store.emit_event(
        surface="chat_repl",
        event_type="turn.completed",
        session_id="sess-1",
        turn_id="turn-1",
        provider="openai",
        model="gpt-5-mini",
        payload={"terminal_reason": "end_turn"},
        metrics={"latency_ms": 2200, "input_tokens": 11, "output_tokens": 7},
    )
    store.emit_event(
        surface="serve_chat",
        event_type="turn.failed",
        status="error",
        session_id="sess-2",
        turn_id="turn-2",
        provider="gemini",
        model="gemini-flash-latest",
        payload={"error_message": "timeout"},
        metrics={"latency_ms": 9000},
    )

    recent = store.list_recent(limit=10, session_id="sess-1")
    assert [row["event_type"] for row in recent][:3] == [
        "turn.completed",
        "turn.fallback",
        "turn.started",
    ]
    assert recent[0]["metrics"]["latency_ms"] == 2200

    stats, failures = store.provider_health_snapshot(
        since_hours=24,
        providers=["openai", "anthropic", "gemini"],
    )
    assert stats["openai"]["calls"] == 1
    assert stats["openai"]["errors"] == 0
    assert stats["openai"]["latencies"] == [2200]
    assert stats["anthropic"]["calls"] == 0
    assert stats["anthropic"]["errors"] == 1
    assert stats["gemini"]["calls"] == 1
    assert stats["gemini"]["errors"] == 1
    assert any(
        row["provider"] == "anthropic" and "rate_limit" in row["description"] for row in failures
    )
    assert any(row["provider"] == "gemini" and "timeout" in row["description"] for row in failures)


def test_runtime_observation_store_projects_tool_calls_and_trace_indexes(test_env) -> None:
    event_log = EventLog(test_env["state"])
    store = RuntimeObservationStore(event_log)

    store.emit_event(
        surface="serve_chat",
        event_type="tool.called",
        session_id="sess-tools",
        turn_id="turn-tools",
        trace_id="trace-tools",
        payload={
            "tool_name": "search_notes",
            "tool_call_id": "tool_1",
            "arguments": {"q": "observability"},
        },
    )
    store.emit_event(
        surface="serve_chat",
        event_type="tool.completed",
        session_id="sess-tools",
        turn_id="turn-tools",
        trace_id="trace-tools",
        payload={
            "tool_name": "search_notes",
            "tool_call_id": "tool_1",
            "result": {"ok": True},
        },
        metrics={"latency_ms": 18},
    )
    store.emit_event(
        surface="serve_chat",
        event_type="approval.required",
        status="waiting",
        session_id="sess-tools",
        turn_id="turn-tools",
        trace_id="trace-tools",
        payload={"request_id": "apr_1"},
    )

    tool_calls = store.list_tool_calls(limit=10, trace_id="trace-tools")
    assert len(tool_calls) == 1
    assert tool_calls[0]["tool_name"] == "search_notes"
    assert tool_calls[0]["status"] == "completed"
    assert tool_calls[0]["latency_ms"] == 18

    event_rows = store.list_event_trace_ids(limit=10, session_id="sess-tools")
    assert event_rows == [
        {"trace_id": "trace-tools", "event_count": 1, "last_ts": event_rows[0]["last_ts"]}
    ]

    tool_rows = store.list_tool_call_trace_ids(limit=10, session_id="sess-tools")
    assert tool_rows == [
        {"trace_id": "trace-tools", "tool_call_count": 1, "last_ts": tool_rows[0]["last_ts"]}
    ]

    coverage = store.trace_coverage(limit_event_types=10)
    assert coverage["events"]["total"] == 1
    assert coverage["events"]["with_trace_id"] == 1
    assert coverage["tool_calls"]["total"] == 1
    assert coverage["tool_calls"]["with_trace_id"] == 1
