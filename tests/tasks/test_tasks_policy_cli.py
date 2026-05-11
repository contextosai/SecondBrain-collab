"""CLI tests for policy bundle preview per task graph scope."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.db.topology import StateDatabase, db_path_for
from brain.state import run_migrations

pytestmark = [pytest.mark.integration]


runner = CliRunner()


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


def _parse_payload(stdout: str) -> dict[str, Any]:
    payload = json.loads(stdout.strip())
    assert isinstance(payload, dict)
    return payload


def test_tasks_policy_applies_risk_scope_for_high_risk_graph(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    high_def = {
        "policy_dsl_v2": {
            "scope": {"risk_tiers": ["high"]},
            "rules": [
                {
                    "rule_id": "R_HIGH",
                    "then": {"allow": True, "requires_approval_gate": "GATE_HIGH_RISK_REVIEW"},
                }
            ],
        }
    }
    low_def = {
        "policy_dsl_v2": {
            "scope": {"risk_tiers": ["low"]},
            "rules": [{"rule_id": "R_LOW", "then": {"allow": True}}],
        }
    }
    global_def = {"policy_dsl_v2": {"rules": [{"rule_id": "R_GLOBAL", "then": {"allow": True}}]}}

    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        conn.execute(
            """
            INSERT INTO policy_bundles (bundle_id, version, priority, status, definition_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, datetime('now'), datetime('now'))
            """,  # noqa: E501
            ("bundle_policy_high", 1, 90, "active", json.dumps(high_def)),
        )
        conn.execute(
            """
            INSERT INTO policy_bundles (bundle_id, version, priority, status, definition_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, datetime('now'), datetime('now'))
            """,  # noqa: E501
            ("bundle_policy_low", 1, 80, "active", json.dumps(low_def)),
        )
        conn.execute(
            """
            INSERT INTO policy_bundles (bundle_id, version, priority, status, definition_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, datetime('now'), datetime('now'))
            """,  # noqa: E501
            ("bundle_policy_global", 1, 70, "active", json.dumps(global_def)),
        )
        conn.commit()

    goal = "Send refund approval notice"
    planned = runner.invoke(app, ["tasks", "plan", goal, "--json"])
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id_for_goal(goal)

    policy = runner.invoke(app, ["tasks", "policy", task_graph_id, "--json"])
    assert policy.exit_code == 0
    payload = _parse_payload(policy.stdout)
    assert payload.get("risk_level") == "high"
    active_ids = set(str(item) for item in payload.get("active_bundle_ids", []))
    assert "bundle_policy_high" in active_ids
    assert "bundle_policy_global" in active_ids
    assert "bundle_policy_low" not in active_ids
    assert "GATE_HIGH_RISK_REVIEW" in [
        str(item) for item in payload.get("template_required_gates", [])
    ]
    assert "GATE_HIGH_RISK_REVIEW" in [
        str(item) for item in payload.get("active_approval_gates", [])
    ]
    assert payload.get("missing_required_gates") == []

    bundles = {
        str(item.get("bundle_id", "")): bool(item.get("selected"))
        for item in payload.get("bundles", [])
        if isinstance(item, dict)
    }
    assert bundles.get("bundle_policy_high") is True
    assert bundles.get("bundle_policy_global") is True
    assert bundles.get("bundle_policy_low") is False


def test_policy_alias_supports_task_graph_scope_preview(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    scoped_intent = {
        "policy_dsl_v2": {
            "scope": {"intents": ["summarization"]},
            "rules": [{"rule_id": "R_SUMMARY", "then": {"allow": True}}],
        }
    }
    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        conn.execute(
            """
            INSERT INTO policy_bundles (bundle_id, version, priority, status, definition_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, datetime('now'), datetime('now'))
            """,  # noqa: E501
            ("bundle_policy_summary", 1, 60, "active", json.dumps(scoped_intent)),
        )
        conn.commit()

    goal = "Summarize weekly notes for leadership"
    planned = runner.invoke(app, ["plan", goal, "--json"])
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id_for_goal(goal)

    policy = runner.invoke(app, ["policy", task_graph_id, "--json"])
    assert policy.exit_code == 0
    payload = _parse_payload(policy.stdout)
    assert payload.get("risk_level") == "low"
    active_ids = set(str(item) for item in payload.get("active_bundle_ids", []))
    assert "bundle_policy_summary" in active_ids


def test_tasks_policy_reports_missing_required_template_gates(test_env) -> None:
    _ = test_env
    goal = "Send refund approval notice"
    planned = runner.invoke(app, ["tasks", "plan", goal, "--json"])
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id_for_goal(goal)

    policy = runner.invoke(app, ["tasks", "policy", task_graph_id, "--json"])
    assert policy.exit_code == 0
    payload = _parse_payload(policy.stdout)
    assert "GATE_HIGH_RISK_REVIEW" in [
        str(item) for item in payload.get("template_required_gates", [])
    ]
    assert "GATE_HIGH_RISK_REVIEW" in [
        str(item) for item in payload.get("missing_required_gates", [])
    ]
