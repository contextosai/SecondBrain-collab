"""Tests for git tools."""

from __future__ import annotations

import subprocess

import pytest

from brain.agent.toolsets.git import (
    _git_blame,
    _git_branch,
    _git_commit,
    _git_conflict_status,
    _git_diff,
    _git_log,
    _git_resolve_conflict,
    _git_search,
    _git_show,
    _git_stash,
    _git_status,
    _sanitize_ref,
)

pytestmark = [pytest.mark.integration]


@pytest.fixture
def git_repo(tmp_path):
    """Create a temporary git repository with an initial commit."""
    subprocess.run(["git", "init"], cwd=tmp_path, capture_output=True, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@test.com"],
        cwd=tmp_path,
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"], cwd=tmp_path, capture_output=True, check=True
    )
    (tmp_path / "README.md").write_text("# Test\n")
    subprocess.run(["git", "add", "."], cwd=tmp_path, capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "initial"], cwd=tmp_path, capture_output=True, check=True
    )
    return tmp_path


def test_sanitize_ref_valid():
    assert _sanitize_ref("HEAD~1") == "HEAD~1"
    assert _sanitize_ref("main") == "main"
    assert _sanitize_ref("origin/main") == "origin/main"
    assert _sanitize_ref("v1.0.0") == "v1.0.0"


def test_sanitize_ref_invalid():
    assert _sanitize_ref("; rm -rf /") is None
    assert _sanitize_ref("$(evil)") is None
    assert _sanitize_ref("ref && echo pwned") is None
    assert _sanitize_ref("") is None


def test_git_status_clean(git_repo):
    result = _git_status({"path": str(git_repo)})
    assert result["returncode"] == 0
    assert result["stdout"].strip() == ""


def test_git_status_modified(git_repo):
    (git_repo / "README.md").write_text("# Modified\n")
    result = _git_status({"path": str(git_repo)})
    assert result["returncode"] == 0
    assert "README.md" in result["stdout"]


def test_git_diff_unstaged(git_repo):
    (git_repo / "README.md").write_text("# Changed\n")
    result = _git_diff({"path": str(git_repo)})
    assert result["returncode"] == 0
    assert "Changed" in result["stdout"]


def test_git_diff_staged(git_repo):
    (git_repo / "README.md").write_text("# Staged\n")
    subprocess.run(["git", "add", "."], cwd=git_repo, capture_output=True)
    result = _git_diff({"path": str(git_repo), "staged": True})
    assert result["returncode"] == 0
    assert "Staged" in result["stdout"]


def test_git_diff_invalid_ref(git_repo):
    result = _git_diff({"path": str(git_repo), "ref": "; rm -rf /"})
    assert "error" in result
    assert "Invalid git ref" in result["error"]


def test_git_log(git_repo):
    result = _git_log({"path": str(git_repo)})
    assert result["returncode"] == 0
    assert "initial" in result["stdout"]


def test_git_log_count(git_repo):
    # Add a second commit
    (git_repo / "second.txt").write_text("second\n")
    subprocess.run(["git", "add", "."], cwd=git_repo, capture_output=True)
    subprocess.run(["git", "commit", "-m", "second commit"], cwd=git_repo, capture_output=True)
    result = _git_log({"path": str(git_repo), "count": 1})
    assert result["returncode"] == 0
    assert "second" in result["stdout"]
    # Should only have 1 line
    lines = [line for line in result["stdout"].strip().splitlines() if line.strip()]
    assert len(lines) == 1


def test_git_commit(git_repo):
    (git_repo / "new_file.txt").write_text("hello\n")
    result = _git_commit(
        {"path": str(git_repo), "message": "add new file", "files": ["new_file.txt"]}
    )
    assert result["returncode"] == 0
    assert "add new file" in result["stdout"] or result["returncode"] == 0
    # Verify the commit exists in log
    log = _git_log({"path": str(git_repo), "count": 1})
    assert "add new file" in log["stdout"]


def test_git_commit_empty_message(git_repo):
    result = _git_commit({"path": str(git_repo), "message": ""})
    assert "error" in result


def test_git_commit_write_gated():
    """git_commit should be in _write_tools when registered."""
    # This is a structural test - verified by checking the registration code
    from unittest.mock import MagicMock

    registry = MagicMock()
    registry.tools = {}
    registry._write_tools = set()

    from brain.agent.toolsets.git import register_git_tools

    register_git_tools(registry)

    assert "git_commit" in registry._write_tools
    assert "git_status" not in registry._write_tools
    assert "git_diff" not in registry._write_tools
    assert "git_log" not in registry._write_tools


def test_register_git_tools_includes_extended_handlers():
    from unittest.mock import MagicMock

    from brain.agent.toolsets.git import register_git_tools

    registry = MagicMock()
    registry.tools = {}
    registry._write_tools = set()

    register_git_tools(registry)

    assert "git_blame" in registry.tools
    assert "git_branch" in registry.tools
    assert "git_stash" in registry.tools
    assert "git_show" in registry.tools
    assert "git_search" in registry.tools
    assert "git_conflict_status" in registry.tools
    assert "git_resolve_conflict" in registry.tools


def test_git_extended_handlers_execute(git_repo):
    blame = _git_blame({"path": str(git_repo), "file": "README.md"})
    assert blame["returncode"] == 0
    assert "# Test" in blame["stdout"]

    branch_create = _git_branch(
        {"path": str(git_repo), "action": "create", "branch_name": "feature/test"}
    )
    assert branch_create["returncode"] == 0
    branch_list = _git_branch({"path": str(git_repo), "action": "list"})
    assert "feature/test" in branch_list["stdout"]

    stash_list = _git_stash({"path": str(git_repo), "action": "list"})
    assert stash_list["returncode"] == 0

    show = _git_show({"path": str(git_repo), "ref": "HEAD", "stat_only": True})
    assert show["returncode"] == 0
    assert "README.md" in show["stdout"]

    search = _git_search({"path": str(git_repo), "pattern": "initial", "mode": "message"})
    assert search["returncode"] == 0
    assert "initial" in search["stdout"]

    conflict_status = _git_conflict_status({"path": str(git_repo)})
    assert conflict_status["returncode"] == 0
    assert conflict_status["conflicted_files"] == []


def test_git_resolve_conflict_manual_requires_content(git_repo):
    result = _git_resolve_conflict(
        {"path": str(git_repo), "file": "README.md", "strategy": "manual"}
    )
    assert "error" in result
