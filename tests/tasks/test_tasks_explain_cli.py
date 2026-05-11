"""CLI tests for task explain command."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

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


def _count_action_gateway_invokes() -> int:
    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM events WHERE event_type = 'action_gateway.invoke'"
        ).fetchone()
    assert row is not None
    return int(row[0])


def _count_task_graph_rows() -> int:
    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.WORK, settings.paths.db_path)) as conn:
        row = conn.execute("SELECT COUNT(*) FROM task_graphs").fetchone()
    assert row is not None
    return int(row[0])


def _parse_payload(stdout: str) -> dict[str, Any]:
    payload = json.loads(stdout.strip())
    assert isinstance(payload, dict)
    return payload


def test_tasks_explain_dependency_reason_and_no_side_effects(test_env) -> None:
    _ = test_env
    planned = runner.invoke(app, ["tasks", "plan", "Prepare sprint summary", "--json"])
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    before_invokes = _count_action_gateway_invokes()
    before_graph_rows = _count_task_graph_rows()

    explained = runner.invoke(app, ["tasks", "explain", task_graph_id, "--json"])
    assert explained.exit_code == 0
    assert '"step_id": "s2"' in explained.stdout
    assert "dependency_pending:s1" in explained.stdout

    after_invokes = _count_action_gateway_invokes()
    after_graph_rows = _count_task_graph_rows()
    assert after_invokes == before_invokes
    assert after_graph_rows == before_graph_rows


def test_tasks_explain_surfaces_pending_approval_gate(test_env) -> None:
    _ = test_env
    goal = "Prepare finance review summary"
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
            ("bundle_explain_gate_decision_lookup", 1, 70, "active", json.dumps(definition)),
        )
        conn.commit()

    blocked = runner.invoke(app, ["tasks", "run", task_graph_id, "--approve-plan"])
    assert blocked.exit_code == 0
    assert "blocked" in blocked.stdout.lower()

    explained = runner.invoke(app, ["tasks", "explain", task_graph_id, "--json"])
    assert explained.exit_code == 0
    assert '"step_id": "s2"' in explained.stdout
    assert "approval_gate_pending:GATE_DECISION_LOOKUP" in explained.stdout


def test_tasks_explain_next_only_shows_frontier_step(test_env) -> None:
    _ = test_env
    planned = runner.invoke(app, ["tasks", "plan", "Prepare weekly digest", "--json"])
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    explained = runner.invoke(app, ["tasks", "explain", task_graph_id, "--next-only", "--json"])
    assert explained.exit_code == 0
    payload = _parse_payload(explained.stdout)
    steps = payload.get("steps")
    assert isinstance(steps, list)
    step_ids = [str(item.get("step_id", "")) for item in steps if isinstance(item, dict)]
    assert step_ids == ["s1"]
    assert payload.get("next_only") is True


def test_tasks_explain_next_only_keeps_gate_blocked_frontier_step(test_env) -> None:
    _ = test_env
    goal = "Prepare finance review summary"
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
            ("bundle_explain_next_only_gate", 1, 70, "active", json.dumps(definition)),
        )
        conn.commit()

    blocked = runner.invoke(app, ["tasks", "run", task_graph_id, "--approve-plan"])
    assert blocked.exit_code == 0
    assert "blocked" in blocked.stdout.lower()

    explained = runner.invoke(app, ["tasks", "explain", task_graph_id, "--next-only", "--json"])
    assert explained.exit_code == 0
    payload = _parse_payload(explained.stdout)
    steps = payload.get("steps")
    assert isinstance(steps, list)
    step_ids = [str(item.get("step_id", "")) for item in steps if isinstance(item, dict)]
    assert step_ids == ["s2"]
    reasons = [str(reason) for reason in (steps[0] or {}).get("reasons", [])] if steps else []
    assert "approval_gate_pending:GATE_DECISION_LOOKUP" in reasons
    assert payload.get("next_only") is True


def test_explain_alias_supports_next_only(test_env) -> None:
    _ = test_env
    planned = runner.invoke(app, ["plan", "Prepare monthly digest", "--json"])
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    explained = runner.invoke(app, ["explain", task_graph_id, "--next-only", "--json"])
    assert explained.exit_code == 0
    payload = _parse_payload(explained.stdout)
    steps = payload.get("steps")
    assert isinstance(steps, list)
    step_ids = [str(item.get("step_id", "")) for item in steps if isinstance(item, dict)]
    assert step_ids == ["s1"]
    assert payload.get("next_only") is True


def test_tasks_explain_can_enforce_template_gates(test_env) -> None:
    _ = test_env
    planned = runner.invoke(
        app, ["tasks", "plan", "Send refund approval notice to customer", "--json"]
    )
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    explained = runner.invoke(
        app,
        ["tasks", "explain", task_graph_id, "--next-only", "--enforce-template-gates", "--json"],
    )
    assert explained.exit_code == 0
    payload = _parse_payload(explained.stdout)
    assert payload.get("enforce_template_gates") is True
    steps = payload.get("steps")
    assert isinstance(steps, list)
    step_ids = [str(item.get("step_id", "")) for item in steps if isinstance(item, dict)]
    assert step_ids == ["s1"]
    reasons = [str(reason) for reason in (steps[0] or {}).get("reasons", [])] if steps else []
    assert "approval_gate_pending:GATE_HIGH_RISK_REVIEW" in reasons


def test_explain_alias_supports_template_gate_enforcement(test_env) -> None:
    _ = test_env
    planned = runner.invoke(app, ["plan", "Send refund approval notice to customer", "--json"])
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    explained = runner.invoke(
        app,
        ["explain", task_graph_id, "--next-only", "--enforce-template-gates", "--json"],
    )
    assert explained.exit_code == 0
    payload = _parse_payload(explained.stdout)
    assert payload.get("enforce_template_gates") is True
    steps = payload.get("steps")
    assert isinstance(steps, list)
    step_ids = [str(item.get("step_id", "")) for item in steps if isinstance(item, dict)]
    assert step_ids == ["s1"]


def test_tasks_explain_includes_resolved_a2a_delegate_config(test_env) -> None:
    _ = test_env
    planned = runner.invoke(
        app,
        [
            "tasks",
            "plan",
            "Prepare delegated specialist summary",
            "--delegate-step",
            "s1",
            "--a2a-to-agent",
            "researcher",
            "--a2a-via",
            "adk",
            "--a2a-agent-card",
            "https://example.com/agent-card.json",
            "--a2a-payload-json",
            '{"priority":"high"}',
            "--json",
        ],
    )
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    explained = runner.invoke(app, ["tasks", "explain", task_graph_id, "--next-only", "--json"])
    assert explained.exit_code == 0
    payload = _parse_payload(explained.stdout)
    steps = payload.get("steps")
    assert isinstance(steps, list)
    assert steps
    first = steps[0]
    assert isinstance(first, dict)
    assert first.get("step_id") == "s1"
    assert first.get("tool_requirements") == ["a2a_delegate"]
    cfg = first.get("a2a_delegate")
    assert isinstance(cfg, dict)
    assert cfg.get("to_agent") == "researcher"
    assert cfg.get("via") == "adk"
    assert cfg.get("agent_card") == "https://example.com/agent-card.json"
    payload_cfg = cfg.get("payload")
    assert isinstance(payload_cfg, dict)
    assert payload_cfg.get("priority") == "high"
