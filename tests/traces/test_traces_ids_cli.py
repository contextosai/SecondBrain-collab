"""CLI tests for `sb traces ids` trace-id index."""

from __future__ import annotations
import pytest

from datetime import datetime, timezone

from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.obs import DecisionTraceStore, RuntimeObservationStore
from brain.state import run_migrations

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_traces_ids_merges_decision_events_and_tool_calls(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    trace_store = DecisionTraceStore(settings.paths.db_path)
    observation_store = RuntimeObservationStore(settings.paths.db_path)

    trace_id = trace_store.record(
        request_id="req_ids_1",
        task_graph_id="tg_ids_1",
        goal="ids index test",
        status="completed",
        started_at=datetime.now(timezone.utc).isoformat(),
        ended_at=datetime.now(timezone.utc).isoformat(),
        latency_ms=4,
        session_id="sess_ids_1",
        step_results=[{"step_id": "s1"}],
        metadata={
            "institutional": {
                "mode": "deliberative",
                "run_graph": {
                    "run_graph_id": "rg_ids_1",
                    "task_id": "tg_ids_1",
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
                    "nodes": [],
                    "edges": [],
                },
                "challenge_report": {
                    "task_id": "tg_ids_1",
                    "owner_role": "critic",
                    "decision_right": "challenge",
                    "issues": [
                        {
                            "severity": "high",
                            "type": "missing_evidence",
                            "description": "Missing primary citation.",
                            "affected_claims": ["claim_1"],
                            "recommended_fix": "Add a source.",
                        }
                    ],
                },
                "policy_decisions": [],
                "memory_write_proposal": {"task_id": "tg_ids_1", "items": []},
            }
        },
    )
    observation_store.emit_event(
        surface="serve_chat",
        event_type="approval.required",
        session_id="sess_ids_1",
        status="waiting",
        trace_id=trace_id,
        payload={"request_id": "apr_ids_1"},
    )
    observation_store.emit_event(
        session_id="sess_ids_1",
        surface="serve_chat",
        event_type="tool.called",
        trace_id=trace_id,
        payload={
            "tool_name": "open_loops",
            "tool_call_id": "tool_ids_1",
            "arguments": {},
        },
    )
    observation_store.emit_event(
        session_id="sess_ids_1",
        surface="serve_chat",
        event_type="tool.completed",
        trace_id=trace_id,
        payload={
            "tool_name": "open_loops",
            "tool_call_id": "tool_ids_1",
            "result": {"ok": True},
        },
        metrics={"latency_ms": 1},
    )

    result = runner.invoke(
        app,
        ["traces", "ids", "--session-id", "sess_ids_1", "--json"],
    )
    assert result.exit_code == 0
    assert trace_id in result.stdout
    assert '"decision_trace_count": 1' in result.stdout
    assert '"event_count": 1' in result.stdout
    assert '"tool_call_count": 1' in result.stdout
    assert '"has_institutional": true' in result.stdout
    assert '"institutional_mode": "deliberative"' in result.stdout
    assert '"challenge_issue_count": 1' in result.stdout


def test_traces_ids_can_filter_governed_and_mode(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    trace_store = DecisionTraceStore(settings.paths.db_path)

    governed_trace = trace_store.record(
        request_id="req_ids_filter_gov_1",
        task_graph_id="tg_ids_filter_gov_1",
        goal="governed ids filter",
        status="completed",
        started_at=datetime.now(timezone.utc).isoformat(),
        ended_at=datetime.now(timezone.utc).isoformat(),
        latency_ms=2,
        session_id="sess_ids_filter_1",
        metadata={
            "institutional": {
                "mode": "recursive",
                "run_graph": {"approval_gate": "MEMORY_WRITE_PROPOSAL"},
                "challenge_report": {"issues": []},
                "policy_decisions": [],
                "memory_write_proposal": {"items": []},
            }
        },
    )
    trace_store.record(
        request_id="req_ids_filter_plain_1",
        task_graph_id="tg_ids_filter_plain_1",
        goal="plain ids filter",
        status="completed",
        started_at=datetime.now(timezone.utc).isoformat(),
        ended_at=datetime.now(timezone.utc).isoformat(),
        latency_ms=2,
        session_id="sess_ids_filter_1",
    )

    result = runner.invoke(
        app,
        [
            "traces",
            "ids",
            "--session-id",
            "sess_ids_filter_1",
            "--governed",
            "--institutional-mode",
            "recursive",
            "--json",
        ],
    )
    assert result.exit_code == 0
    assert governed_trace in result.stdout
    assert '"institutional_mode": "recursive"' in result.stdout
    assert "tg_ids_filter_plain_1" not in result.stdout
