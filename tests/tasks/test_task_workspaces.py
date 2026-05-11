from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from brain.tasks import TaskPlanner
from brain.tasks.workspaces import TaskWorkspaceManager

pytestmark = [pytest.mark.integration]


def _init_repo(repo: Path) -> None:
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "baseline"], cwd=repo, check=True, capture_output=True)


def test_task_workspace_manager_prepares_reuses_and_cleans(temp_dir) -> None:
    repo = temp_dir / "repo"
    repo.mkdir()
    _init_repo(repo)

    state_dir = temp_dir / "state"
    state_dir.mkdir()
    planner = TaskPlanner(state_dir)
    graph = planner.plan("Prepare a release checklist")

    manager = TaskWorkspaceManager(repo_root=repo, db_path=state_dir)
    first = manager.prepare(task_graph_id=graph.task_graph_id)
    assert first.workspace_path.exists()
    assert first.goal == graph.goal
    assert first.status == "active"

    reused = manager.prepare(task_graph_id=graph.task_graph_id)
    assert reused.workspace_id == first.workspace_id
    assert reused.workspace_path == first.workspace_path

    result = manager.cleanup(task_graph_id=graph.task_graph_id)
    assert result.status == "released"
    assert result.cleaned_path == str(first.workspace_path)
    assert not first.workspace_path.exists()
