"""CLI tests for intent/risk classification commands."""

from __future__ import annotations
import pytest

import json
import sqlite3
from typing import Any

from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.institutional import InstitutionalMemoryRecord, InstitutionalMemoryStore
from brain.db.topology import StateDatabase, db_path_for
from brain.tasks import TaskPlanner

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


def _parse_payload(stdout: str) -> dict[str, Any]:
    payload = json.loads(stdout.strip())
    assert isinstance(payload, dict)
    return payload


def test_tasks_classify_json_reports_intent_and_risk(test_env) -> None:
    _ = test_env
    result = runner.invoke(
        app,
        ["tasks", "classify", "Send refund approval notice to customer", "--json"],
    )
    assert result.exit_code == 0

    payload = _parse_payload(result.stdout)
    assert payload.get("intent") == "decision_review"
    assert payload.get("risk_level") == "high"
    assert "refund" in [str(item) for item in payload.get("signals", [])]


def test_classify_alias_matches_tasks_classify(test_env) -> None:
    _ = test_env
    result = runner.invoke(
        app,
        ["classify", "Summarize weekly notes for leadership", "--json"],
    )
    assert result.exit_code == 0

    payload = _parse_payload(result.stdout)
    assert payload.get("intent") == "summarization"
    assert payload.get("risk_level") == "low"


def test_tasks_plan_persists_classifier_metadata(test_env) -> None:
    _ = test_env
    planned = runner.invoke(
        app,
        ["tasks", "plan", "Send refund approval notice to customer", "--json"],
    )
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    settings = get_settings()
    planner = TaskPlanner(settings.paths.db_path)
    graph = planner.load(task_graph_id)
    assert graph is not None
    assert graph.risk_level == "high"
    assert graph.metadata.get("intent") == "decision_review"
    assert "refund" in [str(item) for item in graph.metadata.get("risk_signals", [])]
    constraints = graph.metadata.get("template_constraints")
    assert isinstance(constraints, dict)
    assert "GATE_HIGH_RISK_REVIEW" in [
        str(item) for item in constraints.get("required_approval_gates", [])
    ]
    assert "PO_DECISION_CONTEXT" in [str(item) for item in constraints.get("proof_obligations", [])]

    artifact = planner.get_plan_artifact(task_graph_id)
    assert artifact is not None
    metadata_json = artifact.get("metadata_json")
    metadata = json.loads(str(metadata_json or "{}"))
    assert metadata.get("intent") == "decision_review"
    assert metadata.get("risk_level") == "high"
    artifact_constraints = metadata.get("template_constraints")
    assert isinstance(artifact_constraints, dict)
    assert "GATE_HIGH_RISK_REVIEW" in [
        str(item) for item in artifact_constraints.get("required_approval_gates", [])
    ]


def test_tasks_plan_uses_template_specific_step_titles(test_env) -> None:
    _ = test_env
    planned = runner.invoke(
        app,
        ["tasks", "plan", "Summarize weekly notes for leadership", "--json"],
    )
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    settings = get_settings()
    planner = TaskPlanner(settings.paths.db_path)
    graph = planner.load(task_graph_id)
    assert graph is not None
    assert graph.metadata.get("template_id") == "tpl_summary_local"
    titles = [step.title for step in graph.steps]
    assert "Collect key decisions and open loops" in titles
    assert "Draft summary artifact" in titles


def test_tasks_status_json_includes_classifier_metadata(test_env) -> None:
    _ = test_env
    planned = runner.invoke(
        app,
        ["tasks", "plan", "Send refund approval notice to customer", "--json"],
    )
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    status = runner.invoke(app, ["tasks", "status", task_graph_id, "--json"])
    assert status.exit_code == 0
    assert '"metadata"' in status.stdout
    assert '"intent": "decision_review"' in status.stdout
    assert '"template_id": "tpl_decision_review"' in status.stdout


def test_tasks_status_json_includes_resolved_a2a_delegate_config(test_env) -> None:
    _ = test_env
    planned = runner.invoke(
        app,
        [
            "tasks",
            "plan",
            "Prepare delegated status output",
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

    status = runner.invoke(app, ["tasks", "status", task_graph_id, "--json"])
    assert status.exit_code == 0
    payload = _parse_payload(status.stdout)
    steps = payload.get("steps")
    assert isinstance(steps, list)
    assert steps
    first = steps[0]
    assert isinstance(first, dict)
    assert first.get("step_id") == "s1"
    cfg = first.get("a2a_delegate")
    assert isinstance(cfg, dict)
    assert cfg.get("to_agent") == "researcher"
    assert cfg.get("via") == "adk"
    assert cfg.get("agent_card") == "https://example.com/agent-card.json"


def test_tasks_plan_persists_institutional_precedent_annotations(test_env) -> None:
    _ = test_env
    settings = get_settings()
    institutional_store = InstitutionalMemoryStore(settings.paths.db_path)
    seeded = institutional_store.put(
        InstitutionalMemoryRecord(
            statement="decision_lookup has prior blocked institutional history.",
            provenance=["trace_plan_seed_1", "task_plan_seed_1", "step:s2", "decision_lookup"],
            confidence=0.72,
            accepted_by=["memory_steward"],
            protocol_id="constitutional_society_v1",
            metadata={
                "kind": "tool_reliability",
                "tool_id": "decision_lookup",
                "outcome": "blocked",
            },
        ),
        source_trace_id="trace_plan_seed_1",
        source_run_id="run_plan_seed_1",
    )

    planned = runner.invoke(
        app,
        ["tasks", "plan", "Summarize weekly notes for leadership", "--json"],
    )
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    planner = TaskPlanner(settings.paths.db_path)
    graph = planner.load(task_graph_id)
    assert graph is not None
    assert seeded.record_id in graph.verification_refs
    assert "institutional_precedents" in graph.metadata
    assert "institutional_step_annotations" in graph.metadata
    step2 = next(step for step in graph.steps if step.step_id == "s2")
    assert seeded.record_id in step2.verification_refs
    assert any("decision_lookup" in note for note in step2.uncertainty)
