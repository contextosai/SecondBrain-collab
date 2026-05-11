"""Focused chat workflow and registry flow integration tests."""

from __future__ import annotations

import json

import pytest

from brain.cli import app
from brain.tasks import TaskPlanner

from .helpers import initialized_settings, runner

pytestmark = pytest.mark.integration


def test_chat_build_adk_slash_command_dry_run(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "build_adk_1"],
        input=(
            "/build-adk design the best multi-agentic agent builder --name chat-builder --dry-run\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "ADK Builder Plan:" in result.stdout
    assert "chat-builder" in result.stdout
    assert "blueprint.json" in result.stdout


def test_chat_registry_slash_commands_flow(test_env, tmp_path):
    _ = test_env
    base = tmp_path / "registry_base.json"
    base.write_text(
        json.dumps(
            {
                "templates": [
                    {
                        "template_id": "tpl_chat_base",
                        "intent": "chat_base",
                        "description": "chat base",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    canary = tmp_path / "registry_canary.json"
    canary.write_text(
        json.dumps(
            {
                "templates": [
                    {
                        "template_id": "tpl_chat_canary",
                        "intent": "chat_canary",
                        "description": "chat canary",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--permission-mode",
            "bypass",
            "--session",
            "registry_flow_1",
        ],
        input=(
            f"/registry set task_templates --file {base} --snapshot base --yes\n"
            f"/registry set task_templates --file {canary} --snapshot canary --yes\n"
            "/registry diff task_templates --from base --to canary\n"
            "/registry promote task_templates canary --to active --yes\n"
            "/registry show task_templates --snapshot active\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Registry snapshot updated: scope=task_templates, snapshot=base" in result.stdout
    assert "Registry snapshot updated: scope=task_templates, snapshot=canary" in result.stdout
    assert "Registry Diff (task_templates) base -> canary" in result.stdout
    assert "Registry snapshot promoted: task_templates:canary -> active" in result.stdout
    assert '"snapshot_name": "active"' in result.stdout


def test_chat_registry_set_blocked_in_plan_mode(test_env, tmp_path):
    _ = test_env
    payload = tmp_path / "registry_payload.json"
    payload.write_text(
        json.dumps({"templates": [{"template_id": "tpl_plan_block"}]}), encoding="utf-8"
    )
    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--permission-mode",
            "plan",
            "--session",
            "registry_plan_block_1",
        ],
        input=f"/registry set task_templates --file {payload} --snapshot active --yes\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Plan mode blocks mutating commands like /registry set." in result.stdout


def test_chat_release_flow_slash_command_plans_and_scores_gate(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "release_flow_1"],
        input="/release-flow prepare release candidate for task registry\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Release flow task graph:" in result.stdout
    assert "Release gate recommendation:" in result.stdout


def test_chat_registry_rollout_slash_command(test_env, tmp_path):
    _ = test_env
    payload = tmp_path / "rollout_payload.json"
    payload.write_text(
        json.dumps(
            {
                "templates": [
                    {
                        "template_id": "tpl_rollout_flow",
                        "intent": "rollout_flow",
                        "description": "rollout flow template",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    result = runner.invoke(
        app,
        [
            "chat",
            "--provider",
            "local",
            "--permission-mode",
            "bypass",
            "--session",
            "registry_rollout_1",
        ],
        input=f"/registry-rollout task_templates --file {payload} --snapshot canary --promote --yes\n/exit\n",  # noqa: E501
    )
    assert result.exit_code == 0
    assert "Registry rollout applied: scope=task_templates, snapshot=canary" in result.stdout
    assert "Registry snapshot promoted: task_templates:canary -> active" in result.stdout


def test_chat_incident_flow_slash_command(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "incident_flow_1"],
        input=(
            "/incident-flow Action: @oncall roll back release due: 2026-02-12 "
            "Open question: did migration run?\n"
            "/exit\n"
        ),
    )
    assert result.exit_code == 0
    assert "Incident flow task graph:" in result.stdout
    assert "Incident Triage:" in result.stdout
    assert "Incident Preview" in result.stdout


def test_chat_failed_run_fix_preview_mode(test_env):
    _ = test_env
    settings = initialized_settings()
    planner = TaskPlanner(settings.paths.db_path)
    graph = planner.plan("recover failed deployment workflow")
    graph.status = "failed"
    if graph.steps:
        graph.steps[0].status = "completed"
    if len(graph.steps) > 1:
        graph.steps[1].status = "failed"
    planner.replace_graph(graph, sync_plan_artifact=True)

    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "failed_fix_1"],
        input=f"/failed-run-fix {graph.task_graph_id}\n/exit\n",
    )
    assert result.exit_code == 0
    assert f"Failed Run Fix: {graph.task_graph_id}" in result.stdout
    assert "Resume Dry-Run:" in result.stdout


def test_chat_delegate_flow_plans_delegation(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "delegate_flow_1"],
        input="/delegate-flow investigate flaky parser --to-agent researcher --delegate-step s2\n/exit\n",  # noqa: E501
    )
    assert result.exit_code == 0
    assert "Delegate flow task graph:" in result.stdout
    assert "A2A config: to_agent=researcher, via=local" in result.stdout


def test_chat_weekly_ops_flow_summary(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["chat", "--provider", "local", "--session", "weekly_ops_1"],
        input="/weekly-ops-flow\n/exit\n",
    )
    assert result.exit_code == 0
    assert "Weekly Ops Flow" in result.stdout
    assert "Release gate" in result.stdout
