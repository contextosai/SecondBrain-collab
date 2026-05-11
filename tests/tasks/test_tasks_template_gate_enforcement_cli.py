"""CLI tests for optional template-required gate enforcement."""

from __future__ import annotations

import sqlite3

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.db.topology import StateDatabase, db_path_for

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


def test_tasks_run_without_template_gate_enforcement_stays_compatible(test_env) -> None:
    _ = test_env
    planned = runner.invoke(
        app,
        ["tasks", "plan", "Send refund approval notice to customer", "--json"],
    )
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    run = runner.invoke(app, ["tasks", "run", task_graph_id, "--approve-plan"])
    assert run.exit_code == 0
    assert "completed" in run.stdout.lower()


def test_tasks_run_with_template_gate_enforcement_blocks_until_approved(test_env) -> None:
    _ = test_env
    planned = runner.invoke(
        app,
        ["tasks", "plan", "Send refund approval notice to customer", "--json"],
    )
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    first_run = runner.invoke(
        app,
        ["tasks", "run", task_graph_id, "--approve-plan", "--enforce-template-gates"],
    )
    assert first_run.exit_code == 0
    assert "blocked" in first_run.stdout.lower()
    assert "s1: blocked" in first_run.stdout.lower()

    listed = runner.invoke(app, ["tasks", "gate-list", task_graph_id, "--json"])
    assert listed.exit_code == 0
    assert "GATE_HIGH_RISK_REVIEW" in listed.stdout
    assert "requested" in listed.stdout

    approved = runner.invoke(
        app,
        [
            "tasks",
            "gate-approve",
            task_graph_id,
            "GATE_HIGH_RISK_REVIEW",
            "--decision",
            "approved",
            "--approver",
            "ops_reviewer",
        ],
    )
    assert approved.exit_code == 0

    resumed = runner.invoke(
        app,
        ["tasks", "resume", task_graph_id, "--enforce-template-gates"],
    )
    assert resumed.exit_code == 0
    assert "completed" in resumed.stdout.lower()
