"""CLI smoke tests for decision trace commands."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.db.topology import StateDatabase, db_path_for
from brain.obs import DecisionTraceStore
from brain.state import run_migrations

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _latest_task_graph_id() -> str:
    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.WORK, settings.paths.db_path)) as conn:
        row = conn.execute(
            "SELECT task_graph_id FROM task_graphs ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    assert row is not None
    return str(row[0])


def _latest_trace_id() -> str:
    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        row = conn.execute(
            "SELECT trace_id FROM decision_traces ORDER BY started_at DESC LIMIT 1"
        ).fetchone()
    assert row is not None
    return str(row[0])


def test_traces_commands_after_task_run(test_env) -> None:
    _ = test_env

    planned = runner.invoke(app, ["tasks", "plan", "Prepare weekly status report", "--json"])
    assert planned.exit_code == 0

    task_graph_id = _latest_task_graph_id()
    run = runner.invoke(app, ["tasks", "run", task_graph_id, "--approve-plan"])
    assert run.exit_code == 0

    trace_id = _latest_trace_id()

    listed = runner.invoke(app, ["traces", "list", "--json"])
    assert listed.exit_code == 0
    assert trace_id in listed.stdout

    shown = runner.invoke(app, ["traces", "show", trace_id, "--json"])
    assert shown.exit_code == 0
    assert '"trace_id"' in shown.stdout

    replayed = runner.invoke(app, ["traces", "replay", trace_id, "--json"])
    assert replayed.exit_code == 0
    assert '"plan"' in replayed.stdout


def test_traces_list_json_includes_institutional_summary_fields(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    trace_id = DecisionTraceStore(settings.paths.db_path).record(
        request_id="req_list_inst_1",
        task_graph_id="tg_list_inst_1",
        goal="list institutional fields",
        status="completed",
        started_at=datetime.now(timezone.utc).isoformat(),
        ended_at=datetime.now(timezone.utc).isoformat(),
        latency_ms=3,
        session_id="sess_list_inst_1",
        metadata={
            "institutional": {
                "mode": "deliberative",
                "run_graph": {
                    "run_graph_id": "rg_list_inst_1",
                    "task_id": "tg_list_inst_1",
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
                    "task_id": "tg_list_inst_1",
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
                "memory_write_proposal": {"task_id": "tg_list_inst_1", "items": []},
            }
        },
    )

    listed = runner.invoke(app, ["traces", "list", "--session-id", "sess_list_inst_1", "--json"])
    assert listed.exit_code == 0
    assert trace_id in listed.stdout
    assert '"has_institutional": true' in listed.stdout
    assert '"institutional_mode": "deliberative"' in listed.stdout
    assert '"challenge_issue_count": 1' in listed.stdout


def test_traces_list_can_filter_governed_and_mode(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    trace_store = DecisionTraceStore(settings.paths.db_path)
    governed_trace = trace_store.record(
        request_id="req_list_filter_gov_1",
        task_graph_id="tg_list_filter_gov_1",
        goal="governed list filter",
        status="completed",
        started_at=datetime.now(timezone.utc).isoformat(),
        ended_at=datetime.now(timezone.utc).isoformat(),
        latency_ms=2,
        session_id="sess_list_filter_1",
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
        request_id="req_list_filter_plain_1",
        task_graph_id="tg_list_filter_plain_1",
        goal="plain list filter",
        status="completed",
        started_at=datetime.now(timezone.utc).isoformat(),
        ended_at=datetime.now(timezone.utc).isoformat(),
        latency_ms=2,
        session_id="sess_list_filter_1",
    )

    listed = runner.invoke(
        app,
        [
            "traces",
            "list",
            "--session-id",
            "sess_list_filter_1",
            "--governed",
            "--institutional-mode",
            "recursive",
            "--json",
        ],
    )
    assert listed.exit_code == 0
    assert governed_trace in listed.stdout
    assert '"institutional_mode": "recursive"' in listed.stdout
    assert "tg_list_filter_plain_1" not in listed.stdout
