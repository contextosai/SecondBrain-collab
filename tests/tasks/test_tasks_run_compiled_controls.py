"""CLI tests for compiled-control enforcement during tasks run."""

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


def test_tasks_run_compiled_controls_enforce_bundle_tool_prohibitions(test_env) -> None:
    _ = test_env
    goal = "Prepare customer update summary"

    planned = runner.invoke(app, ["tasks", "plan", goal, "--json"])
    assert planned.exit_code == 0

    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.WORK, settings.paths.db_path)) as conn:
        row = conn.execute(
            "SELECT task_graph_id FROM task_graphs ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    assert row is not None
    task_graph_id = str(row[0])

    definition = {
        "policy_dsl_v2": {
            "rules": [
                {
                    "rule_id": "R_PROHIBIT_DECISION_LOOKUP",
                    "applies_to": {"intent": goal},
                    "when": {"path": "intent", "op": "eq", "value": goal},
                    "then": {"allow": True, "prohibits": ["decision_lookup"]},
                    "rationale": "Prohibit decision lookup for this intent",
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
            ("bundle_cli_prohibit_decision_lookup", 1, 50, "active", json.dumps(definition)),
        )
        conn.commit()

    run = runner.invoke(
        app,
        ["tasks", "run", task_graph_id, "--approve-plan", "--compiled-controls"],
    )
    assert run.exit_code == 0
    assert "Run status:" in run.stdout
    assert "failed" in run.stdout.lower()
    assert "s2: failed" in run.stdout.lower()
