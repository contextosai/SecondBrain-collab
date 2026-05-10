"""CLI tests for A2A delegation options on tasks plan."""

from __future__ import annotations
import pytest

import json
import sqlite3

from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.db.topology import StateDatabase, db_path_for
from brain.tasks import TaskPlanner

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


def test_tasks_plan_can_route_selected_steps_to_a2a_delegate(test_env) -> None:
    _ = test_env
    goal = "Prepare roadmap with delegated specialist review"
    planned = runner.invoke(
        app,
        [
            "tasks",
            "plan",
            goal,
            "--delegate-step",
            "s1",
            "--a2a-to-agent",
            "researcher",
            "--a2a-via",
            "local",
            "--a2a-payload-json",
            '{"priority":"high"}',
            "--json",
        ],
    )
    assert planned.exit_code == 0

    task_graph_id = _latest_task_graph_id_for_goal(goal)
    planner = TaskPlanner(get_settings().paths.db_path)
    graph = planner.load(task_graph_id)
    assert graph is not None

    step_by_id = {step.step_id: step for step in graph.steps}
    assert step_by_id["s1"].tool_requirements == ["a2a_delegate"]
    assert step_by_id["s2"].tool_requirements != ["a2a_delegate"]

    cfg = graph.metadata.get("a2a_delegate")
    assert isinstance(cfg, dict)
    assert cfg.get("to_agent") == "researcher"
    assert cfg.get("via") == "local"
    payload = cfg.get("payload")
    assert isinstance(payload, dict)
    assert payload.get("priority") == "high"

    with sqlite3.connect(db_path_for(StateDatabase.WORK, get_settings().paths.db_path)) as conn:
        row = conn.execute(
            "SELECT metadata_json FROM plan_artifacts WHERE task_graph_id = ?",
            (task_graph_id,),
        ).fetchone()
    assert row is not None
    artifact_metadata = json.loads(row[0] or "{}")
    assert isinstance(artifact_metadata.get("a2a_delegate"), dict)


def test_tasks_plan_rejects_unknown_delegate_step(test_env) -> None:
    _ = test_env
    planned = runner.invoke(
        app,
        [
            "tasks",
            "plan",
            "Prepare delegated update",
            "--delegate-step",
            "s99",
        ],
    )
    assert planned.exit_code == 1
    assert "Unknown --delegate-step values" in planned.stdout


def test_tasks_plan_requires_agent_card_for_adk_delegate(test_env) -> None:
    _ = test_env
    planned = runner.invoke(
        app,
        [
            "tasks",
            "plan",
            "Prepare delegated update",
            "--a2a-via",
            "adk",
            "--delegate-step",
            "s1",
        ],
    )
    assert planned.exit_code == 1
    assert "--a2a-agent-card is required" in planned.stdout


def test_plan_alias_supports_delegate_options(test_env) -> None:
    _ = test_env
    goal = "Alias planning with delegated step"
    planned = runner.invoke(
        app,
        [
            "plan",
            goal,
            "--delegate-step",
            "s1",
            "--a2a-to-agent",
            "specialist",
            "--json",
        ],
    )
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id_for_goal(goal)
    graph = TaskPlanner(get_settings().paths.db_path).load(task_graph_id)
    assert graph is not None
    step_by_id = {step.step_id: step for step in graph.steps}
    assert step_by_id["s1"].tool_requirements == ["a2a_delegate"]
