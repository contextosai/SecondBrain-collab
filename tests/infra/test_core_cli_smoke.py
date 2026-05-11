"""Core CLI integration smoke tests."""

from __future__ import annotations

import json
import sqlite3

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.db.topology import StateDatabase, db_path_for
from brain.state import EventLog

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_graph_build_query_show(test_env):
    vault = test_env["vault"]
    result = runner.invoke(app, ["graph", "build", "--path", str(vault)])
    assert result.exit_code == 0
    assert "Graph build complete" in result.stdout

    q = runner.invoke(app, ["graph", "query", "type:Doc"])
    assert q.exit_code == 0
    assert "Graph query" in q.stdout

    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.KNOWLEDGE, settings.paths.db_path)) as conn:
        row = conn.execute("SELECT node_id FROM graph_nodes LIMIT 1").fetchone()
    assert row is not None
    show = runner.invoke(app, ["graph", "show", row[0]])
    assert show.exit_code == 0
    assert "Neighbors" in show.stdout or "source:" in show.stdout


def test_pack_persists_versioned_context_pack(test_env):
    vault = test_env["vault"]
    runner.invoke(app, ["ingest", str(vault)])
    result = runner.invoke(app, ["pack", "Summarize open loops", "--md"])
    assert result.exit_code == 0
    assert "Context Pack" in result.stdout

    settings = get_settings()
    pack_dir = settings.paths.state_dir / "context_packs"
    assert pack_dir.exists()
    assert any(pack_dir.glob("cp_*.json"))


def test_decisions_extract_and_list(test_env):
    vault = test_env["vault"]
    sample = vault / "sample_project.md"
    result = runner.invoke(app, ["decisions", "extract", str(sample), "--project", "demo"])
    assert result.exit_code == 0
    assert "Extracted decisions" in result.stdout or "No decisions detected" in result.stdout

    listed = runner.invoke(app, ["decisions", "list", "--project", "demo"])
    assert listed.exit_code == 0
    assert "Decision Catalog" in listed.stdout or "No decisions in catalog" in listed.stdout


def test_tasks_plan_and_run_safe_mode(test_env):
    plan = runner.invoke(app, ["tasks", "plan", "Prepare agenda for partner meeting", "--json"])
    assert plan.exit_code == 0
    plan_payload = json.loads(plan.stdout)
    assert plan_payload["task_graph_id"]
    assert plan_payload["plan_artifact"]["status"] == "planned"

    # Extract id from JSON output by looking up latest row.
    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.WORK, settings.paths.db_path)) as conn:
        row = conn.execute(
            "SELECT task_graph_id FROM task_graphs ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    assert row is not None
    task_graph_id = row[0]

    run = runner.invoke(app, ["tasks", "run", task_graph_id, "--approve-plan"])
    assert run.exit_code == 0
    assert "Run status:" in run.stdout


def test_top_level_plan_and_run_aliases(test_env):
    _ = test_env
    planned = runner.invoke(app, ["plan", "Prepare release checklist", "--json"])
    assert planned.exit_code == 0
    planned_payload = json.loads(planned.stdout)
    assert planned_payload["task_graph_id"]
    assert planned_payload["plan_artifact"]["status"] == "planned"

    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.WORK, settings.paths.db_path)) as conn:
        row = conn.execute(
            "SELECT task_graph_id FROM task_graphs ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    assert row is not None
    task_graph_id = row[0]

    run = runner.invoke(app, ["run", task_graph_id, "--approve-plan", "--permission-mode", "ask"])
    assert run.exit_code == 0
    assert "Run status:" in run.stdout


def test_plan_permission_mode_blocks_write_steps(test_env):
    _ = test_env
    planned = runner.invoke(app, ["plan", "update vault index with latest notes", "--json"])
    assert planned.exit_code == 0

    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.WORK, settings.paths.db_path)) as conn:
        row = conn.execute(
            "SELECT task_graph_id FROM task_graphs ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    assert row is not None
    task_graph_id = row[0]

    run = runner.invoke(
        app, ["run", task_graph_id, "--approve-plan", "--yes", "--permission-mode", "plan"]
    )
    assert run.exit_code == 0
    assert "Run status:" in run.stdout
    assert "failed" in run.stdout.lower()


def test_tasks_run_requires_plan_approval(test_env):
    _ = test_env
    planned = runner.invoke(app, ["plan", "Prepare sprint plan", "--json"])
    assert planned.exit_code == 0

    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.WORK, settings.paths.db_path)) as conn:
        row = conn.execute(
            "SELECT task_graph_id FROM task_graphs ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    assert row is not None
    task_graph_id = row[0]

    blocked = runner.invoke(app, ["tasks", "run", task_graph_id])
    assert blocked.exit_code == 1
    assert "Plan approval required" in blocked.stdout


def test_tasks_approve_then_run(test_env):
    _ = test_env
    planned = runner.invoke(app, ["plan", "Review deployment checklist", "--json"])
    assert planned.exit_code == 0

    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.WORK, settings.paths.db_path)) as conn:
        row = conn.execute(
            "SELECT task_graph_id FROM task_graphs ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    assert row is not None
    task_graph_id = row[0]

    approved = runner.invoke(app, ["tasks", "approve", task_graph_id])
    assert approved.exit_code == 0
    assert "Plan approved" in approved.stdout or "already approved" in approved.stdout

    run = runner.invoke(app, ["tasks", "run", task_graph_id, "--permission-mode", "ask"])
    assert run.exit_code == 0
    assert "Run status:" in run.stdout


def test_tasks_status_and_top_level_status_alias(test_env):
    _ = test_env
    planned = runner.invoke(app, ["plan", "Prepare API migration checklist", "--json"])
    assert planned.exit_code == 0

    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.WORK, settings.paths.db_path)) as conn:
        row = conn.execute(
            "SELECT task_graph_id FROM task_graphs ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    assert row is not None
    task_graph_id = row[0]

    status_task = runner.invoke(app, ["tasks", "status", task_graph_id])
    assert status_task.exit_code == 0
    assert "Task graph:" in status_task.stdout
    assert "Plan artifact:" in status_task.stdout

    status_top = runner.invoke(app, ["status", task_graph_id, "--json"])
    assert status_top.exit_code == 0
    assert "task_graph_id" in status_top.stdout


def test_events_table_records_core_commands(test_env):
    vault = test_env["vault"]
    runner.invoke(app, ["ingest", str(vault)])
    runner.invoke(app, ["graph", "build", "--path", str(vault)])
    runner.invoke(app, ["pack", "Core CLI summary"])

    settings = get_settings()
    event_log = EventLog(settings.paths.db_path)
    events = event_log.get_recent_events(limit=50)
    event_types = {e["event_type"] for e in events}
    assert "ingest" in event_types
    assert "graph.build" in event_types
    assert "context_pack.created" in event_types
