from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from brain.autotune.gitops import GitOps

pytestmark = [pytest.mark.integration]


def _init_repo(repo: Path) -> None:
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
    (repo / "brain" / "retrieve").mkdir(parents=True)
    (repo / "brain" / "retrieve" / "profile.yaml").write_text(
        "top_k: 5\nvector_weight: 0.7\n", encoding="utf-8"
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "baseline"], cwd=repo, check=True, capture_output=True)


def test_gitops_dry_run_workspace_does_not_mutate_repo(temp_dir) -> None:
    repo = temp_dir / "repo"
    repo.mkdir()
    _init_repo(repo)
    gitops = GitOps(repo)

    workspace = gitops.create_workspace(
        lane="vault_retrieval",
        run_id="run1",
        base_ref=gitops.current_commit(),
        dry_run=True,
    )
    try:
        (workspace.path / "brain" / "retrieve" / "profile.yaml").write_text(
            "top_k: 7\nvector_weight: 0.6\n",
            encoding="utf-8",
        )
        assert "top_k: 5" in (repo / "brain" / "retrieve" / "profile.yaml").read_text(
            encoding="utf-8"
        )
    finally:
        gitops.cleanup_workspace(workspace)


def test_gitops_worktree_commit_and_cleanup(temp_dir) -> None:
    repo = temp_dir / "repo"
    repo.mkdir()
    _init_repo(repo)
    gitops = GitOps(repo)
    base_ref = gitops.current_commit()

    workspace = gitops.create_workspace(
        lane="vault_retrieval",
        run_id="run2",
        base_ref=base_ref,
        dry_run=False,
    )
    try:
        target = workspace.path / "brain" / "retrieve" / "profile.yaml"
        target.write_text("top_k: 7\nvector_weight: 0.6\n", encoding="utf-8")
        commit = gitops.commit_workspace(workspace, message="autotune candidate")
        branch = gitops.branch_name(lane="vault_retrieval", run_id="run2")
        gitops.create_branch(branch_name=branch, commit=commit)
        assert (
            branch
            in subprocess.run(
                ["git", "-C", str(repo), "branch", "--list", branch],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
        )
    finally:
        gitops.cleanup_workspace(workspace)

    assert not workspace.path.exists()
