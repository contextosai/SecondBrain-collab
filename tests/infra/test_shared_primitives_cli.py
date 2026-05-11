"""CLI integration tests for the shared primitive surfaces."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from brain.agent_builder.models import AgentManifest, CapabilitiesSpec
from brain.agent_builder.registry import AgentRegistry
from brain.cli import app
from brain.config import get_settings
from brain.db.topology import StateDatabase, db_path_for

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _init_repo(repo: Path) -> None:
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
    _write(repo / "README.md", "# Demo\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "baseline"], cwd=repo, check=True, capture_output=True)


def _latest_task_graph_id() -> str:
    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.WORK, settings.paths.db_path)) as conn:
        row = conn.execute(
            "SELECT task_graph_id FROM task_graphs ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    assert row is not None
    return str(row[0])


def test_task_workspace_cli_round_trip(test_env, monkeypatch) -> None:
    temp_dir = test_env["temp_dir"]
    repo = temp_dir / "repo"
    repo.mkdir()
    _init_repo(repo)
    monkeypatch.chdir(repo)

    planned = runner.invoke(app, ["tasks", "plan", "Prepare release checklist", "--json"])
    assert planned.exit_code == 0
    task_graph_id = _latest_task_graph_id()

    prepared = runner.invoke(app, ["tasks", "workspace", "prepare", task_graph_id, "--json"])
    assert prepared.exit_code == 0
    prepared_payload = json.loads(prepared.stdout)
    assert prepared_payload["task_graph_id"] == task_graph_id
    assert prepared_payload["status"] == "active"
    assert Path(prepared_payload["workspace_path"]).exists()

    shown = runner.invoke(app, ["tasks", "workspace", "show", task_graph_id, "--json"])
    assert shown.exit_code == 0
    shown_payload = json.loads(shown.stdout)
    assert shown_payload["workspace_id"] == prepared_payload["workspace_id"]

    workspace_path = Path(prepared_payload["workspace_path"])
    (workspace_path / "release.md").write_text("ready\n", encoding="utf-8")
    dirty_status = runner.invoke(app, ["tasks", "workspace", "status", task_graph_id, "--json"])
    assert dirty_status.exit_code == 0
    dirty_payload = json.loads(dirty_status.stdout)
    assert dirty_payload["merge_ready"] is False
    assert "uncommitted_changes" in dirty_payload["merge_blockers"]

    subprocess.run(["git", "add", "release.md"], cwd=workspace_path, check=True)
    subprocess.run(
        ["git", "commit", "-m", "candidate release note"],
        cwd=workspace_path,
        check=True,
        capture_output=True,
    )
    ready_status = runner.invoke(app, ["tasks", "workspace", "status", task_graph_id, "--json"])
    assert ready_status.exit_code == 0
    ready_payload = json.loads(ready_status.stdout)
    assert ready_payload["merge_ready"] is True
    assert ready_payload["git"]["has_candidate_commit"] is True

    promote_check = runner.invoke(app, ["tasks", "workspace", "promote", task_graph_id, "--json"])
    assert promote_check.exit_code == 0
    promote_payload = json.loads(promote_check.stdout)
    assert promote_payload["merge_ready"] is True
    assert promote_payload["applied"] is False
    assert promote_payload["candidate_commit_count"] == 1
    assert promote_payload["candidate_commits"][0]["subject"] == "candidate release note"

    review_blocked = runner.invoke(
        app,
        [
            "tasks",
            "workspace",
            "promote",
            task_graph_id,
            "--require-review",
            "--json",
        ],
    )
    assert review_blocked.exit_code == 0
    review_blocked_payload = json.loads(review_blocked.stdout)
    assert review_blocked_payload["merge_ready"] is False
    assert "review_required" in review_blocked_payload["merge_blockers"]

    reviewed_check = runner.invoke(
        app,
        [
            "tasks",
            "workspace",
            "promote",
            task_graph_id,
            "--require-review",
            "--reviewed-by",
            "release-owner",
            "--json",
        ],
    )
    assert reviewed_check.exit_code == 0
    reviewed_payload = json.loads(reviewed_check.stdout)
    assert reviewed_payload["merge_ready"] is True
    assert reviewed_payload["reviewed_by"] == "release-owner"

    listed_status = runner.invoke(app, ["tasks", "workspace", "status", "--json"])
    assert listed_status.exit_code == 0
    listed_payload = json.loads(listed_status.stdout)
    assert listed_payload["merge_ready_count"] >= 1

    promoted = runner.invoke(
        app,
        ["tasks", "workspace", "promote", task_graph_id, "--apply", "--yes", "--json"],
    )
    assert promoted.exit_code == 0
    promoted_payload = json.loads(promoted.stdout)
    assert promoted_payload["applied"] is True
    assert (repo / "release.md").read_text(encoding="utf-8") == "ready\n"

    cleaned = runner.invoke(app, ["tasks", "workspace", "cleanup", task_graph_id, "--json"])
    assert cleaned.exit_code == 0
    cleaned_payload = json.loads(cleaned.stdout)
    assert cleaned_payload["status"] == "released"


def test_registry_skill_and_agent_cli_flow(test_env, monkeypatch) -> None:
    temp_dir = test_env["temp_dir"]
    repo = temp_dir / "workspace_repo"
    nested = repo / "apps" / "cli"
    nested.mkdir(parents=True)
    (repo / ".git").mkdir()
    _write(repo / "AGENTS.md", "root guidance")
    _write(repo / "apps" / "AGENTS.md", "app guidance")
    _write(
        repo / "skills" / "demo-skill" / "SKILL.md",
        """---
name: demo-skill
description: Demo skill
version: 0.1.0
triggers:
  - demo
allowed-tools:
  - shell
---

# Demo skill
Use for demo tasks.
""",
    )
    monkeypatch.chdir(nested)

    settings = get_settings()
    settings.skills.roots = [repo / "skills"]
    AgentRegistry.from_settings(settings).register_agent(
        AgentManifest(
            name="Registry Demo Agent",
            capabilities=CapabilitiesSpec(intents=["planning"], tags=["demo"]),
        )
    )

    instructions = runner.invoke(app, ["agents", "instructions", "--json"])
    assert instructions.exit_code == 0
    instructions_payload = json.loads(instructions.stdout)
    assert len(instructions_payload["layers"]) == 2

    refreshed = runner.invoke(app, ["skills", "registry-refresh", "--json"])
    assert refreshed.exit_code == 0
    refreshed_payload = json.loads(refreshed.stdout)
    assert refreshed_payload["count"] >= 1
    assert any(item["name"] == "demo-skill" for item in refreshed_payload["skills"])

    snapshot = runner.invoke(
        app,
        ["agents", "registry-snapshot", "--persist", "--snapshot", "canary", "--json"],
    )
    assert snapshot.exit_code == 0
    snapshot_payload = json.loads(snapshot.stdout)
    assert snapshot_payload["scope"] == "agents_skills"
    assert snapshot_payload["persisted_snapshot"]["snapshot_name"] == "canary"
    assert any(item["name"] == "Registry Demo Agent" for item in snapshot_payload["agents"])


def test_artifact_eval_and_adapter_inventory_cli_flow(test_env, tmp_path) -> None:
    _ = test_env
    artifact = tmp_path / "summary.json"
    artifact.write_text('{"status": "ok"}', encoding="utf-8")

    run_result = runner.invoke(app, ["eval", "artifact-run", str(artifact), "--json"])
    assert run_result.exit_code == 0
    run_payload = json.loads(run_result.stdout)
    assert run_payload["status"] == "passed"
    assert run_payload["total"] == 1

    report = runner.invoke(app, ["eval", "artifact-report", "--json"])
    assert report.exit_code == 0
    report_payload = json.loads(report.stdout)
    assert report_payload["status"] == "passed"
    assert len(report_payload["cases"]) >= 1

    adapters = runner.invoke(app, ["mcp", "adapters", "--json"])
    assert adapters.exit_code == 0
    adapter_payload = json.loads(adapters.stdout)
    ids = {row["adapter_id"] for row in adapter_payload["adapters"]}
    assert "github" in ids
    assert "artifact_tools" in ids
    assert "codex_cli" in ids
