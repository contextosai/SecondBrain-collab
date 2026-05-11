"""CLI tests for resume behavior (skip already completed steps)."""

from __future__ import annotations

import json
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


def _count_vault_search_invokes() -> int:
    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        row = conn.execute(
            """
            SELECT COUNT(*)
            FROM events
            WHERE event_type = 'action_gateway.invoke'
              AND inputs_json LIKE '%"capability": "vault_search"%'
            """
        ).fetchone()
    assert row is not None
    return int(row[0])


def _count_decision_lookup_invokes() -> int:
    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        row = conn.execute(
            """
            SELECT COUNT(*)
            FROM events
            WHERE event_type = 'action_gateway.invoke'
              AND inputs_json LIKE '%"capability": "decision_lookup"%'
            """
        ).fetchone()
    assert row is not None
    return int(row[0])


def _count_decision_traces(task_graph_id: str) -> int:
    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM decision_traces WHERE task_graph_id = ?",
            (task_graph_id,),
        ).fetchone()
    assert row is not None
    return int(row[0])


def _latest_trace_step_ids(task_graph_id: str) -> list[str]:
    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        row = conn.execute(
            """
            SELECT step_results_json
            FROM decision_traces
            WHERE task_graph_id = ?
            ORDER BY started_at DESC
            LIMIT 1
            """,
            (task_graph_id,),
        ).fetchone()
    assert row is not None
    payload = json.loads(str(row[0] or "[]"))
    return [str(item.get("step_id", "")) for item in payload if isinstance(item, dict)]


def test_tasks_resume_skips_completed_steps(test_env) -> None:
    _ = test_env
    goal = "Prepare board update summary"

    planned = runner.invoke(app, ["tasks", "plan", goal, "--json"])
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    settings = get_settings()
    definition = {
        "policy_dsl_v2": {
            "rules": [
                {
                    "rule_id": "R_GATE_DECISION_LOOKUP",
                    "applies_to": {"task": "decision_lookup"},
                    "when": {"path": "action", "op": "eq", "value": "decision_lookup"},
                    "then": {"allow": True, "requires_approval_gate": "GATE_DECISION_LOOKUP"},
                    "rationale": "Require human gate for decision lookup",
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
            ("bundle_resume_gate_decision_lookup", 1, 60, "active", json.dumps(definition)),
        )
        conn.commit()

    first_run = runner.invoke(app, ["tasks", "run", task_graph_id, "--approve-plan"])
    assert first_run.exit_code == 0
    assert "blocked" in first_run.stdout.lower()

    initial_vault_search_calls = _count_vault_search_invokes()
    assert initial_vault_search_calls == 1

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
            "ops_lead",
        ],
    )
    assert approved.exit_code == 0

    resumed = runner.invoke(app, ["tasks", "resume", task_graph_id])
    assert resumed.exit_code == 0
    assert "completed" in resumed.stdout.lower()

    after_resume_vault_search_calls = _count_vault_search_invokes()
    assert after_resume_vault_search_calls == 1


def test_tasks_resume_from_step_reruns_tail_only(test_env) -> None:
    _ = test_env
    goal = "Prepare quarterly stakeholder update"

    planned = runner.invoke(app, ["tasks", "plan", goal, "--json"])
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    first_run = runner.invoke(app, ["tasks", "run", task_graph_id, "--approve-plan"])
    assert first_run.exit_code == 0
    assert "completed" in first_run.stdout.lower()

    initial_vault_search_calls = _count_vault_search_invokes()
    initial_decision_lookup_calls = _count_decision_lookup_invokes()
    assert initial_vault_search_calls == 1
    assert initial_decision_lookup_calls == 1

    resumed = runner.invoke(app, ["tasks", "resume", task_graph_id, "--from-step", "s2"])
    assert resumed.exit_code == 0
    assert "completed" in resumed.stdout.lower()

    after_resume_vault_search_calls = _count_vault_search_invokes()
    after_resume_decision_lookup_calls = _count_decision_lookup_invokes()
    resumed_steps = _latest_trace_step_ids(task_graph_id)
    assert after_resume_vault_search_calls == 1
    assert after_resume_decision_lookup_calls == 1
    assert "s2" in resumed_steps and "s3" in resumed_steps
    assert "s1" not in resumed_steps


def test_tasks_resume_from_unknown_step_returns_error(test_env) -> None:
    _ = test_env
    planned = runner.invoke(app, ["tasks", "plan", "Prepare sprint notes", "--json"])
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    run_once = runner.invoke(app, ["tasks", "run", task_graph_id, "--approve-plan"])
    assert run_once.exit_code == 0

    resumed = runner.invoke(app, ["tasks", "resume", task_graph_id, "--from-step", "s99"])
    assert resumed.exit_code == 1
    assert "Unknown step_id for resume" in resumed.stdout


def test_tasks_resume_force_step_reruns_only_single_step(test_env) -> None:
    _ = test_env
    planned = runner.invoke(app, ["tasks", "plan", "Prepare monthly summary", "--json"])
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    first_run = runner.invoke(app, ["tasks", "run", task_graph_id, "--approve-plan"])
    assert first_run.exit_code == 0
    assert "completed" in first_run.stdout.lower()

    resumed = runner.invoke(app, ["tasks", "resume", task_graph_id, "--force-step", "s2"])
    assert resumed.exit_code == 0
    assert "completed" in resumed.stdout.lower()

    resumed_steps = _latest_trace_step_ids(task_graph_id)
    assert resumed_steps == ["s2"]


def test_tasks_resume_rejects_from_step_and_force_step_together(test_env) -> None:
    _ = test_env
    planned = runner.invoke(app, ["tasks", "plan", "Prepare launch checklist", "--json"])
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    run_once = runner.invoke(app, ["tasks", "run", task_graph_id, "--approve-plan"])
    assert run_once.exit_code == 0

    resumed = runner.invoke(
        app,
        ["tasks", "resume", task_graph_id, "--from-step", "s2", "--force-step", "s2"],
    )
    assert resumed.exit_code == 1
    assert "either --from-step or --force-step" in resumed.stdout


def test_tasks_resume_dry_run_has_no_side_effects(test_env) -> None:
    _ = test_env
    planned = runner.invoke(app, ["tasks", "plan", "Prepare roadmap summary", "--json"])
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    first_run = runner.invoke(app, ["tasks", "run", task_graph_id, "--approve-plan"])
    assert first_run.exit_code == 0

    before_gateway = _count_vault_search_invokes() + _count_decision_lookup_invokes()
    before_traces = _count_decision_traces(task_graph_id)

    preview = runner.invoke(
        app, ["tasks", "resume", task_graph_id, "--from-step", "s2", "--dry-run"]
    )
    assert preview.exit_code == 0
    assert "Resume Dry-Run" in preview.stdout
    assert "run" in preview.stdout

    after_gateway = _count_vault_search_invokes() + _count_decision_lookup_invokes()
    after_traces = _count_decision_traces(task_graph_id)
    assert after_gateway == before_gateway
    assert after_traces == before_traces


def test_tasks_resume_force_step_dry_run_preview(test_env) -> None:
    _ = test_env
    planned = runner.invoke(app, ["tasks", "plan", "Prepare planning summary", "--json"])
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    run_once = runner.invoke(app, ["tasks", "run", task_graph_id, "--approve-plan"])
    assert run_once.exit_code == 0

    preview = runner.invoke(
        app, ["tasks", "resume", task_graph_id, "--force-step", "s2", "--dry-run"]
    )
    assert preview.exit_code == 0
    assert "Resume Dry-Run" in preview.stdout
    assert "s2" in preview.stdout
    assert "skip_completed" in preview.stdout
