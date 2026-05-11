"""Unit tests for extracted serve helper modules."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from brain.background_sessions.models import BackgroundSessionCheckpoint, BackgroundSessionRecord
from brain.background_sessions.store import BackgroundSessionStore
from brain.chat.session_store import SessionStore
from brain.serve import create_serve_app
from brain.serve.payloads import (
    automation_payload,
    background_session_payload,
    integration_payload,
    session_detail_payload,
    workflow_automation_payload,
)
from brain.serve.services import resolve_command_effect
from brain.serve.static_ui import should_fallback_to_spa
from brain.state import EventLog

pytestmark = [pytest.mark.integration]


def test_resolve_command_effect_prefers_longest_matching_path() -> None:
    schema = {
        "commands": [
            {"path": ["sb"], "effect": "read_only", "path_str": "sb"},
            {"path": ["sb", "doctor"], "effect": "read_only", "path_str": "sb doctor"},
            {
                "path": ["sb", "doctor", "repair"],
                "effect": "side_effecting",
                "path_str": "sb doctor repair",
            },
        ]
    }

    effect, path_str = resolve_command_effect(["doctor", "repair", "--dry-run"], schema)
    assert effect == "side_effecting"
    assert path_str == "sb doctor repair"


def test_integration_and_automation_payloads_include_run_summary() -> None:
    now = datetime.now(timezone.utc)
    record = SimpleNamespace(
        integration_id="int_123",
        integration_type="github",
        status="active",
        config={"repo": "owner/repo", "interval_seconds": 300},
        last_success_at=(now - timedelta(seconds=600)).isoformat(),
        to_dict=lambda: {
            "integration_id": "int_123",
            "status": "active",
            "integration_type": "github",
        },
    )

    class _FakeStore:
        def list_runs(self, integration_id: str, limit: int = 10):
            _ = (integration_id, limit)
            return [
                SimpleNamespace(to_dict=lambda: {"run_id": "run_1", "status": "failed"}),
                SimpleNamespace(to_dict=lambda: {"run_id": "run_2", "status": "completed"}),
            ]

        def count_runs(self, integration_id: str) -> int:
            assert integration_id == "int_123"
            return 2

    store = _FakeStore()
    automation = automation_payload(store, record, include_runs=True)
    integration = integration_payload(store, record, include_runs=True)

    assert automation["due"] is True
    assert automation["source"] == "owner/repo"
    assert automation["recent_failure_count"] == 1
    assert automation["runs"][0]["run_id"] == "run_1"
    assert integration["latest_run_status"] == "failed"
    assert integration["run_count"] == 2
    assert integration["lag_seconds"] is not None


def test_workflow_automation_payload_marks_due_and_uses_project_source() -> None:
    now = datetime.now(timezone.utc)
    record = SimpleNamespace(
        automation_id="wfa_123",
        name="Daily Review",
        prompt="Review the queue and create a task.",
        schedule="interval:300",
        status="active",
        task_priority="high",
        project_id="proj_ops",
        created_at=now.isoformat(),
        updated_at=now.isoformat(),
        last_run_at=None,
        next_run_at=(now - timedelta(minutes=5)).isoformat(),
        last_task_id=None,
        to_dict=lambda: {
            "automation_id": "wfa_123",
            "name": "Daily Review",
            "schedule": "interval:300",
            "status": "active",
            "project_id": "proj_ops",
        },
    )

    payload = workflow_automation_payload(record)

    assert payload["due"] is True
    assert payload["source"] == "project:proj_ops"
    assert payload["schedule_kind"] == "interval"


def test_session_detail_payload_serializes_tool_calls(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token=None, enforce_approvals=False)
    services = app.state.services
    event_log = EventLog(app.state.settings.paths.db_path)
    session_store = SessionStore(event_log)
    session_id = "serve_helper_session"
    session_store.create(
        session_id=session_id,
        provider="openai",
        model="gpt-5-mini",
        web_mode="auto",
        title="Helper session",
    )
    event_log.log_chat_message(session_id=session_id, role="user", content="hello")
    session_store.append_event(session_id, "antahkarana", {"decision": "focus"})
    session_store.append_event(
        session_id,
        "tool_outcome",
        {"tool_name": "write_file", "status": "ok", "tool_call_id": "tool_helper_1"},
    )
    session_store.append_event(
        session_id,
        "policy_decision",
        {
            "subject": "write_file",
            "outcome": "approved",
            "reason": "Operator approved this write.",
        },
    )
    session_store.append_event(
        session_id,
        "context_warning",
        {"level": "warning", "message": "Context window is getting full."},
    )
    session_store.append_event(
        session_id,
        "context_compacted",
        {"before_messages": 12, "after_messages": 6, "tokens_saved": 480},
    )
    session_store.append_event(
        session_id,
        "transport_diagnostic",
        {
            "provider_requested": "openai",
            "provider_actual": "openai",
            "status": "ready",
        },
    )
    session_store.append_event(
        session_id,
        "loop_warning",
        {
            "status": "blocked",
            "signal": "repeated_tool_signature",
            "reason": "same cycle",
            "repeat_count": 3,
            "max_repeats": 3,
        },
    )
    services.observation_store.emit_event(
        session_id=session_id,
        surface="serve_chat",
        event_type="tool.called",
        payload={
            "tool_name": "write_file",
            "tool_call_id": "tool_helper_1",
            "arguments": {"path": "vault/demo.md"},
        },
    )
    services.observation_store.emit_event(
        session_id=session_id,
        surface="serve_chat",
        event_type="tool.completed",
        payload={
            "tool_name": "write_file",
            "tool_call_id": "tool_helper_1",
            "result": {"ok": True},
        },
        metrics={"latency_ms": 12},
    )

    payload = session_detail_payload(services, session_id)
    assert payload["session"]["session_id"] == session_id
    assert payload["events"][0]["type"] == "antahkarana"
    assert payload["tool_calls"][0]["tool_name"] == "write_file"
    assert payload["tool_calls"][0]["tool_args_json"]["path"] == "vault/demo.md"
    inspection = payload["inspection"]
    assert inspection["recent_tool_outcomes"][0]["payload"]["tool_name"] == "write_file"
    assert inspection["policy_decisions"][0]["payload"]["outcome"] == "approved"
    assert [row["type"] for row in inspection["compaction_warnings"]] == [
        "context_warning",
        "context_compacted",
    ]
    assert inspection["transport_diagnostics"][0]["payload"]["status"] == "ready"
    assert inspection["loop_warnings"][0]["payload"]["signal"] == "repeated_tool_signature"
    assert payload["stats"]["policy_decision_count"] == 1
    assert payload["stats"]["context_compaction_count"] == 1
    assert payload["stats"]["loop_warning_count"] == 1


def test_background_session_payload_includes_agent_health_snapshot(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token=None, enforce_approvals=False)
    services = app.state.services
    session_id = "bg_health_snapshot"
    now = datetime.now(timezone.utc)

    bg_store = BackgroundSessionStore(app.state.settings.paths.db_path)
    record = bg_store.create(
        BackgroundSessionRecord(
            session_id=session_id,
            engine="native",
            runner_kind="chat",
            status="running",
            title="Health scout",
            goal="Exercise health snapshot risks.",
            provider="openai",
            model="gpt-5-mini",
            last_heartbeat_at=(now - timedelta(minutes=22)).isoformat(),
            attempt_count=1,
            max_retries=3,
        )
    )
    bg_store.add_checkpoint(
        BackgroundSessionCheckpoint(
            session_id=session_id,
            sequence=1,
            checkpoint_type="state",
            status="ready",
            summary_text="Read the current diagnostics.",
            resume_cursor="state:1",
            created_at=(now - timedelta(minutes=20)).isoformat(),
        )
    )

    session_store = SessionStore(EventLog(app.state.settings.paths.db_path))
    session_store.create(
        session_id=session_id,
        provider="openai",
        model="gpt-5-mini",
        web_mode="auto",
        title="Health scout",
    )
    session_store.append_event(
        session_id,
        "policy_decision",
        {"subject": "write_file", "outcome": "approved"},
    )
    session_store.append_event(
        session_id,
        "loop_warning",
        {
            "status": "blocked",
            "signal": "repeated_tool_signature",
            "reason": "same tool failed repeatedly",
        },
    )
    for _ in range(3):
        session_store.append_event(
            session_id,
            "plan_update",
            {"summary_text": "Retry the same diagnostics plan before changing tools."},
        )
    services.observation_store.emit_event(
        session_id=session_id,
        surface="serve_chat",
        event_type="tool.failed",
        payload={
            "tool_name": "write_file",
            "tool_call_id": "tool_health_1",
            "result": {"error": "permission denied"},
        },
        metrics={"latency_ms": 40},
    )
    services.observation_store.emit_event(
        session_id=session_id,
        surface="serve_chat",
        event_type="tool.failed",
        payload={
            "tool_name": "write_file",
            "tool_call_id": "tool_health_2",
            "result": {"error": "permission denied"},
        },
        metrics={"latency_ms": 35},
    )

    payload = background_session_payload(services, record, bg_store=bg_store)
    health = payload["health"]
    codes = {flag["code"] for flag in health["risk_flags"]}
    assert health["session_id"] == session_id
    assert health["tone"] == "bad"
    assert health["score"] < 100
    assert {
        "stale_heartbeat",
        "loop_warning",
        "tool_failures",
        "repeated_failed_tool",
        "repeated_plan",
    }.issubset(codes)
    assert health["budget"]["failed_tool_calls"] == 2
    assert health["budget"]["max_tool_latency_ms"] == 40
    assert health["audit"]["policy_decisions"] == 1
    assert health["audit"]["warning_events"] == 1
    assert health["approvals"]["policy_decision_count"] == 1
    assert health["approvals"]["last_policy_decision"]["outcome"] == "approved"
    assert health["evidence"]["latest_checkpoint"]["resume_cursor"] == "state:1"
    assert health["evidence"]["recent_tool_outcome"] is None
    assert health["memory"]["scope"] == "session"
    assert health["memory"]["provenance"]["source_run_id"] == session_id
    assert health["memory"]["provenance"]["timestamp"]
    assert health["memory"]["spaces"][0]["source"] == session_id
    assert health["memory"]["spaces"][0]["timestamp"]
    assert any(row["code"] == "repeated_failed_tool" for row in health["warnings"])
    assert health["recovery"]["can_branch"] is True
    assert health["recovery"]["safe_point"]["resume_cursor"] == "state:1"


def test_should_fallback_to_spa_excludes_api_routes() -> None:
    assert should_fallback_to_spa("agent") is True
    assert should_fallback_to_spa("automations") is True
    assert should_fallback_to_spa("chat") is True
    assert should_fallback_to_spa("chat/session-1") is False
    assert should_fallback_to_spa("assets/index.js") is False
    assert should_fallback_to_spa("docs-site") is False
    assert should_fallback_to_spa("/docs-site/") is False
    assert should_fallback_to_spa("docs-site/index.html") is False
    assert should_fallback_to_spa("health") is False
    assert should_fallback_to_spa("settings/profile") is True
