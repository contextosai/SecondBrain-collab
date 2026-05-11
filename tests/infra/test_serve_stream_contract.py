from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from brain.agent.tool_outcomes import ToolTimeout
from brain.chat.session_store import SessionStore
from brain.serve.chat_runtime import STREAM_EVENT_TYPES, QueueCallbacks, sse_event
from brain.serve.services import build_services


class _InlineLoop:
    def call_soon_threadsafe(self, fn, *args):  # noqa: ANN001
        fn(*args)


class _Queue:
    def __init__(self) -> None:
        self.items: list[dict[str, object]] = []

    def put_nowait(self, item):  # noqa: ANN001
        self.items.append(item)


class _Warning:
    level = "critical"
    message = "Near context budget"
    tokens_used = 980
    budget_tokens = 1000


def _frontend_handled_events() -> set[str]:
    repo_root = Path(__file__).resolve().parents[2]
    source = (repo_root / "serve-ui/src/lib/chat.ts").read_text(encoding="utf-8")
    match = re.search(r"HANDLED_EVENT_TYPES = new Set\(\[(.*?)\]\);", source, re.S)
    assert match is not None
    return set(re.findall(r'"([^"]+)"', match.group(1)))


def test_stream_events_match_frontend_contract() -> None:
    assert set(STREAM_EVENT_TYPES) == _frontend_handled_events()


def test_sse_event_serializes_runtime_state_values() -> None:
    encoded = sse_event(
        {
            "type": "session_state",
            "payload": {
                "created_at": datetime(2026, 5, 6, 12, 0, tzinfo=timezone.utc),
                "path": Path("/tmp/session-state.json"),
                "tags": {"chat", "serve"},
                "ratio": float("inf"),
            },
        }
    )

    decoded = json.loads(encoded.decode("utf-8").removeprefix("data: ").strip())
    assert decoded["payload"]["created_at"] == "2026-05-06T12:00:00+00:00"
    assert decoded["payload"]["path"] == "/tmp/session-state.json"
    assert sorted(decoded["payload"]["tags"]) == ["chat", "serve"]
    assert decoded["payload"]["ratio"] is None


def test_queue_callbacks_emit_tool_outcome_and_diagnostics(test_env) -> None:
    _ = test_env
    services = build_services(enforce_approvals=True)
    queue = _Queue()
    session_id = "serve_contract_sess"
    callbacks = QueueCallbacks(
        loop=_InlineLoop(),
        queue=queue,
        session_store=SessionStore(services.event_log),
        session_id=session_id,
        services=services,
        turn_id="turn_1",
        provider="openai",
        model_name="gpt-5-mini",
        person_id="local_ui",
        agent_id="serve_chat",
        turn_request={"message": "hi"},
    )

    callbacks.on_tool_outcome(
        ToolTimeout(
            call_id="call-1",
            tool_name="local_search",
            deadline_s=1.0,
            elapsed_ms=1200,
        )
    )
    callbacks.on_context_warning(_Warning())
    callbacks.on_context_compacted(10, 5, 400)
    callbacks.on_tool_validation_error("local_search", ["missing query"], 1)
    callbacks.on_tool_selected(12, 4, "roadmap")
    callbacks.emit_policy_decision(
        {
            "subject": "tool_execution",
            "outcome": "approval_required",
            "reason": "write requires approval",
            "source": "test",
        }
    )
    callbacks.emit_sandbox_notice(
        {
            "requested_backend": "serve_chat",
            "resolved_backend": "local_in_process",
            "isolation": "best_effort",
        }
    )
    callbacks.emit_transport_diagnostic(
        {
            "provider_requested": "anthropic",
            "provider_actual": "openai",
            "status": "degraded",
        }
    )
    callbacks.on_loop_warning(
        {
            "status": "blocked",
            "signal": "repeated_tool_signature",
            "reason": "same cycle",
            "repeat_count": 3,
            "max_repeats": 3,
            "tool_names": ["local_search"],
            "signature": "abc123",
            "step": 3,
        }
    )
    callbacks._emit("subagent_event", {"agent_id": "subagent_1", "status": "completed"})

    queue_types = [item["type"] for item in queue.items]
    assert "tool_outcome" in queue_types
    assert "context_warning" in queue_types
    assert "context_compacted" in queue_types
    assert "tool_validation_error" in queue_types
    assert "tool_selected" in queue_types
    assert "policy_decision" in queue_types
    assert "sandbox_notice" in queue_types
    assert "transport_diagnostic" in queue_types
    assert "loop_warning" in queue_types
    assert "subagent_event" in queue_types

    stored_types = [
        event.type for event in SessionStore(services.event_log).list_events(session_id, limit=20)
    ]
    assert "tool_outcome" in stored_types
    assert "context_warning" in stored_types
    assert "context_compacted" in stored_types
    assert "tool_validation_error" in stored_types
    assert "tool_selected" in stored_types
    assert "policy_decision" in stored_types
    assert "sandbox_notice" in stored_types
    assert "transport_diagnostic" in stored_types
    assert "loop_warning" in stored_types
    assert "subagent_event" in stored_types
