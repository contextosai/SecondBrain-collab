"""CLI tests for `sb traces correlation` unified trace view."""

from __future__ import annotations
import pytest

from datetime import datetime, timedelta, timezone
import json

from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.obs import DecisionTraceStore, RuntimeObservationStore
from brain.state import EventLog, run_migrations

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_traces_correlation_joins_decision_event_and_tool_call(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    trace_store = DecisionTraceStore(settings.paths.db_path)
    observation_store = RuntimeObservationStore(settings.paths.db_path)

    trace_id = trace_store.record(
        request_id="req_corr_1",
        task_graph_id="tg_corr_1",
        goal="correlation test",
        status="completed",
        started_at=datetime.now(timezone.utc).isoformat(),
        ended_at=datetime.now(timezone.utc).isoformat(),
        latency_ms=3,
        session_id="sess_corr_1",
        step_results=[{"step_id": "s1"}],
    )
    observation_store.emit_event(
        surface="serve_chat",
        event_type="approval.required",
        session_id="sess_corr_1",
        status="waiting",
        trace_id=trace_id,
        payload={"request_id": "apr_corr_1"},
    )
    observation_store.emit_event(
        session_id="sess_corr_1",
        surface="serve_chat",
        event_type="tool.called",
        trace_id=trace_id,
        payload={
            "tool_name": "open_loops",
            "tool_call_id": "tool_corr_1",
            "arguments": {},
        },
    )
    observation_store.emit_event(
        session_id="sess_corr_1",
        surface="serve_chat",
        event_type="tool.completed",
        trace_id=trace_id,
        payload={
            "tool_name": "open_loops",
            "tool_call_id": "tool_corr_1",
            "result": {"ok": True},
        },
        metrics={"latency_ms": 1},
    )

    result = runner.invoke(
        app,
        ["traces", "correlation", trace_id, "--json"],
    )
    assert result.exit_code == 0
    assert trace_id in result.stdout
    assert '"has_decision_trace": true' in result.stdout
    assert '"events": 1' in result.stdout
    assert '"tool_calls": 1' in result.stdout
    assert '"timeline"' in result.stdout


def test_traces_correlation_resolves_latest_trace_from_session(test_env) -> None:
    _ = test_env
    settings = get_settings()
    trace_store = DecisionTraceStore(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)

    trace_id = trace_store.record(
        request_id="req_corr_session_1",
        task_graph_id="tg_corr_session_1",
        goal="correlation session fallback test",
        status="completed",
        started_at=datetime.now(timezone.utc).isoformat(),
        ended_at=datetime.now(timezone.utc).isoformat(),
        latency_ms=2,
        session_id="sess_corr_fallback_1",
        step_results=[{"step_id": "s1"}],
    )
    event_log.log_event(
        event_type="runtime.correlation.fallback",
        actor="agent",
        session_id="sess_corr_fallback_1",
        status="completed",
        trace_id=trace_id,
    )

    result = runner.invoke(
        app,
        ["traces", "correlation", "--session-id", "sess_corr_fallback_1", "--json"],
    )
    assert result.exit_code == 0
    assert trace_id in result.stdout
    assert '"trace_id"' in result.stdout


def test_traces_correlation_can_inline_institutional_summary_json(test_env) -> None:
    _ = test_env
    settings = get_settings()
    trace_store = DecisionTraceStore(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)

    trace_id = trace_store.record(
        request_id="req_corr_inst_1",
        task_graph_id="tg_corr_inst_1",
        goal="correlation institutional test",
        status="completed",
        started_at=datetime.now(timezone.utc).isoformat(),
        ended_at=datetime.now(timezone.utc).isoformat(),
        latency_ms=3,
        session_id="sess_corr_inst_1",
        step_results=[{"step_id": "s1"}],
        metadata={
            "institutional": {
                "mode": "deliberative",
                "surface": "tasks_orchestrator",
                "run_graph": {
                    "run_graph_id": "rg_corr_inst_1",
                    "task_id": "tg_corr_inst_1",
                    "mode": "deliberative",
                    "owner_role": "orchestrator",
                    "approval_gate": "MEMORY_WRITE_PROPOSAL",
                    "budget_scope": {
                        "max_depth": 2,
                        "max_tokens": 12000,
                        "max_tool_calls": 8,
                        "max_wall_time_sec": 20,
                        "memory_write_scope": "proposal_only",
                        "allow_external_side_effects": False,
                    },
                    "evidence_refs": [],
                    "challenge_refs": [],
                    "verification_refs": [],
                    "uncertainty": [],
                    "contradictions": [],
                    "reconciliation_status": "pending",
                    "nodes": [
                        {
                            "node_id": "role:planner",
                            "label": "Planner",
                            "kind": "role",
                            "owner_role": "planner",
                            "status": "completed",
                            "detail": {},
                        }
                    ],
                    "edges": [],
                },
                "challenge_report": {
                    "task_id": "tg_corr_inst_1",
                    "owner_role": "critic",
                    "decision_right": "challenge",
                    "issues": [],
                },
                "policy_decisions": [],
            }
        },
    )
    event_log.log_event(
        event_type="runtime.correlation.institutional",
        actor="agent",
        session_id="sess_corr_inst_1",
        status="completed",
        trace_id=trace_id,
    )

    result = runner.invoke(
        app,
        ["traces", "correlation", trace_id, "--institutional-summary", "--json"],
    )
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["trace_id"] == trace_id
    assert payload["institutional_summary"]["counts"]["run_graph_nodes"] == 1
    assert (
        payload["institutional_summary"]["institutional"]["run_graph"]["approval_gate"]
        == "MEMORY_WRITE_PROPOSAL"
    )


def test_traces_correlation_can_resolve_governed_trace_from_session(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    trace_store = DecisionTraceStore(settings.paths.db_path)
    session_id = "sess_corr_governed_1"
    earlier = datetime.now(timezone.utc) - timedelta(minutes=5)
    governed_trace_id = trace_store.record(
        request_id="req_corr_governed_1",
        task_graph_id="tg_corr_governed_1",
        goal="governed correlation session fallback",
        status="completed",
        started_at=earlier.isoformat(),
        ended_at=(earlier + timedelta(seconds=1)).isoformat(),
        latency_ms=1,
        session_id=session_id,
        metadata={
            "institutional": {
                "mode": "recursive",
                "run_graph": {"approval_gate": "MEMORY_WRITE_PROPOSAL"},
                "challenge_report": {"issues": []},
                "policy_decisions": [],
            }
        },
    )
    later = datetime.now(timezone.utc)
    trace_store.record(
        request_id="req_corr_plain_1",
        task_graph_id="tg_corr_plain_1",
        goal="plain correlation session fallback",
        status="completed",
        started_at=later.isoformat(),
        ended_at=(later + timedelta(seconds=1)).isoformat(),
        latency_ms=1,
        session_id=session_id,
    )

    result = runner.invoke(
        app,
        [
            "traces",
            "correlation",
            "--session-id",
            session_id,
            "--governed",
            "--institutional-mode",
            "recursive",
            "--json",
        ],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["trace_id"] == governed_trace_id

    text_result = runner.invoke(
        app,
        [
            "traces",
            "correlation",
            "--session-id",
            session_id,
            "--governed",
            "--institutional-mode",
            "recursive",
        ],
    )
    assert text_result.exit_code == 0
    assert "Filters:" in text_result.stdout
    assert "governed=yes" in text_result.stdout
    assert "institutional_mode=recursive" in text_result.stdout
