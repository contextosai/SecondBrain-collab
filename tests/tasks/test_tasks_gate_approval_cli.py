"""CLI tests for gate approval lifecycle in task runs."""

from __future__ import annotations

import json
import sqlite3

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.db.topology import StateDatabase, db_path_for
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


def _latest_task_graph_id_for_goal(goal: str) -> str:
    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.WORK, settings.paths.db_path)) as conn:
        row = conn.execute(
            """
            SELECT task_graph_id
            FROM task_graphs
            WHERE goal = ?
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (goal,),
        ).fetchone()
    assert row is not None
    return str(row[0])


def test_tasks_gate_approval_unblocks_blocked_run(test_env) -> None:
    _ = test_env

    goal = "Prepare finance review notes"
    planned = runner.invoke(app, ["tasks", "plan", goal, "--json"])
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    settings = get_settings()
    definition = {
        "policy_dsl_v2": {
            "rules": [
                {
                    "rule_id": "R_REQUIRE_GATE_DECISION_LOOKUP",
                    "applies_to": {"task": "decision_lookup"},
                    "when": {"path": "action", "op": "eq", "value": "decision_lookup"},
                    "then": {"allow": True, "requires_approval_gate": "GATE_DECISION_LOOKUP"},
                    "rationale": "Decision lookup requires approval",
                }
            ]
        }
    }
    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        conn.execute(
            """
            INSERT INTO policy_bundles (bundle_id, version, priority, status, definition_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, datetime('now'), datetime('now'))
            """,  # noqa: E501
            ("bundle_gate_decision_lookup", 1, 40, "active", json.dumps(definition)),
        )
        conn.commit()

    first_run = runner.invoke(app, ["tasks", "run", task_graph_id, "--approve-plan"])
    assert first_run.exit_code == 0
    assert "Run status:" in first_run.stdout
    assert "blocked" in first_run.stdout.lower()

    listed = runner.invoke(app, ["tasks", "gate-list", task_graph_id, "--json"])
    assert listed.exit_code == 0
    assert "GATE_DECISION_LOOKUP" in listed.stdout
    assert "requested" in listed.stdout

    approved = runner.invoke(
        app,
        [
            "tasks",
            "gate-approve",
            task_graph_id,
            "GATE_DECISION_LOOKUP",
            "--decision",
            "approved",
            "--approver",
            "qa_reviewer",
        ],
    )
    assert approved.exit_code == 0

    second_run = runner.invoke(app, ["tasks", "run", task_graph_id])
    assert second_run.exit_code == 0
    assert "Run status:" in second_run.stdout
    assert "completed" in second_run.stdout.lower()


def test_risk_scoped_policy_bundle_applies_only_to_high_risk_tasks(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    high_goal = "Send refund approval notice to customer"
    definition = {
        "policy_dsl_v2": {
            "scope": {"risk_tiers": ["high"]},
            "rules": [
                {
                    "rule_id": "R_HIGH_RISK_PROHIBIT_DECISION_LOOKUP",
                    "applies_to": {"intent": high_goal},
                    "when": {"path": "intent", "op": "eq", "value": high_goal},
                    "then": {"allow": True, "prohibits": ["decision_lookup"]},
                }
            ],
        }
    }
    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        conn.execute(
            """
            INSERT INTO policy_bundles (bundle_id, version, priority, status, definition_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, datetime('now'), datetime('now'))
            """,  # noqa: E501
            ("bundle_high_risk_only", 1, 80, "active", json.dumps(definition)),
        )
        conn.commit()

    low_goal = "Prepare sprint summary"
    low_plan = runner.invoke(app, ["tasks", "plan", low_goal, "--json"])
    assert low_plan.exit_code == 0
    low_graph_id = _latest_task_graph_id_for_goal(low_goal)
    low_run = runner.invoke(app, ["tasks", "run", low_graph_id, "--approve-plan"])
    assert low_run.exit_code == 0
    assert "completed" in low_run.stdout.lower()

    high_plan = runner.invoke(app, ["tasks", "plan", high_goal, "--json"])
    assert high_plan.exit_code == 0
    high_graph_id = _latest_task_graph_id_for_goal(high_goal)
    high_run = runner.invoke(app, ["tasks", "run", high_graph_id, "--approve-plan"])
    assert high_run.exit_code == 0
    assert "failed" in high_run.stdout.lower()
    assert "s2: failed" in high_run.stdout.lower()
