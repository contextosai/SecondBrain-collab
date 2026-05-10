"""Tests for SOTA git toolset additions (blame, branch, stash, show, search, conflict)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

pytestmark = [pytest.mark.integration]


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """Create a minimal git repo with one commit."""
    subprocess.run(["git", "init"], cwd=tmp_path, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@test.com"], cwd=tmp_path, capture_output=True
    )
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, capture_output=True)
    (tmp_path / "file.txt").write_text("line1\nline2\nline3\n")
    subprocess.run(["git", "add", "."], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial commit"], cwd=tmp_path, capture_output=True)
    return tmp_path


def _call(fn_name: str, args: dict[str, Any]) -> dict[str, Any]:
    import brain.agent.toolsets.git as mod

    fn = getattr(mod, fn_name)
    return fn(args)


# ---------------------------------------------------------------------------
# git_blame
# ---------------------------------------------------------------------------


class TestGitBlame:
    def test_basic(self, git_repo):
        result = _call("_git_blame", {"path": str(git_repo), "file": "file.txt"})
        assert result.get("returncode") == 0
        assert "line1" in result.get("stdout", "")

    def test_line_range(self, git_repo):
        result = _call(
            "_git_blame",
            {"path": str(git_repo), "file": "file.txt", "start_line": 1, "end_line": 2},
        )
        assert result.get("returncode") == 0

    def test_missing_file(self, git_repo):
        result = _call("_git_blame", {"path": str(git_repo), "file": "nope.txt"})
        assert result.get("returncode") != 0

    def test_no_file_arg(self, git_repo):
        result = _call("_git_blame", {"path": str(git_repo)})
        assert "error" in result


# ---------------------------------------------------------------------------
# git_branch
# ---------------------------------------------------------------------------


class TestGitBranch:
    def test_list(self, git_repo):
        result = _call("_git_branch", {"path": str(git_repo), "action": "list"})
        assert result.get("returncode") == 0

    def test_create(self, git_repo):
        result = _call(
            "_git_branch", {"path": str(git_repo), "action": "create", "branch_name": "feature-x"}
        )
        assert result.get("returncode") == 0

    def test_switch(self, git_repo):
        _call("_git_branch", {"path": str(git_repo), "action": "create", "branch_name": "feat"})
        result = _call(
            "_git_branch", {"path": str(git_repo), "action": "switch", "branch_name": "feat"}
        )
        assert result.get("returncode") == 0

    def test_delete(self, git_repo):
        _call("_git_branch", {"path": str(git_repo), "action": "create", "branch_name": "todelete"})
        result = _call(
            "_git_branch", {"path": str(git_repo), "action": "delete", "branch_name": "todelete"}
        )
        assert result.get("returncode") == 0

    def test_invalid_name(self, git_repo):
        result = _call(
            "_git_branch", {"path": str(git_repo), "action": "create", "branch_name": "$(evil)"}
        )
        assert "error" in result

    def test_unknown_action(self, git_repo):
        result = _call("_git_branch", {"path": str(git_repo), "action": "frobnicate"})
        assert "error" in result


# ---------------------------------------------------------------------------
# git_stash
# ---------------------------------------------------------------------------


class TestGitStash:
    def test_list_empty(self, git_repo):
        result = _call("_git_stash", {"path": str(git_repo), "action": "list"})
        assert result.get("returncode") == 0

    def test_save_and_pop(self, git_repo):
        (git_repo / "file.txt").write_text("modified\n")
        save = _call("_git_stash", {"path": str(git_repo), "action": "save", "message": "wip"})
        assert save.get("returncode") == 0
        pop = _call("_git_stash", {"path": str(git_repo), "action": "pop", "index": 0})
        assert pop.get("returncode") == 0

    def test_unknown_action(self, git_repo):
        result = _call("_git_stash", {"path": str(git_repo), "action": "nope"})
        assert "error" in result


# ---------------------------------------------------------------------------
# git_show
# ---------------------------------------------------------------------------


class TestGitShow:
    def test_head(self, git_repo):
        result = _call("_git_show", {"path": str(git_repo)})
        assert result.get("returncode") == 0
        assert "initial commit" in result.get("stdout", "")

    def test_stat_only(self, git_repo):
        result = _call("_git_show", {"path": str(git_repo), "stat_only": True})
        assert result.get("returncode") == 0

    def test_invalid_ref(self, git_repo):
        result = _call("_git_show", {"path": str(git_repo), "ref": "$(evil)"})
        assert "error" in result


# ---------------------------------------------------------------------------
# git_search
# ---------------------------------------------------------------------------


class TestGitSearch:
    def test_message_search(self, git_repo):
        result = _call("_git_search", {"path": str(git_repo), "pattern": "initial"})
        assert result.get("returncode") == 0
        assert "initial" in result.get("stdout", "")

    def test_author_search(self, git_repo):
        result = _call("_git_search", {"path": str(git_repo), "pattern": "Test", "mode": "author"})
        assert result.get("returncode") == 0

    def test_diff_search(self, git_repo):
        result = _call("_git_search", {"path": str(git_repo), "pattern": "line1", "mode": "diff"})
        assert result.get("returncode") == 0

    def test_missing_pattern(self, git_repo):
        result = _call("_git_search", {"path": str(git_repo), "pattern": ""})
        assert "error" in result

    def test_unknown_mode(self, git_repo):
        result = _call("_git_search", {"path": str(git_repo), "pattern": "x", "mode": "unknown"})
        assert "error" in result


# ---------------------------------------------------------------------------
# git_conflict_status
# ---------------------------------------------------------------------------


class TestGitConflictStatus:
    def test_no_conflicts(self, git_repo):
        result = _call("_git_conflict_status", {"path": str(git_repo)})
        assert result["conflicted_files"] == []

    def test_file_conflict_markers(self, git_repo):
        # Write a file with fake conflict markers
        conflict_file = git_repo / "conflict.txt"
        conflict_file.write_text("<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> branch\n")
        result = _call("_git_conflict_status", {"path": str(git_repo), "file": "conflict.txt"})
        assert result["has_conflict_markers"] is True
        assert len(result["conflict_markers"]) == 3


# ---------------------------------------------------------------------------
# git_resolve_conflict
# ---------------------------------------------------------------------------


class TestGitResolveConflict:
    def test_missing_file(self, git_repo):
        result = _call(
            "_git_resolve_conflict", {"path": str(git_repo), "file": "", "strategy": "ours"}
        )
        assert "error" in result

    def test_invalid_strategy(self, git_repo):
        result = _call(
            "_git_resolve_conflict", {"path": str(git_repo), "file": "f.txt", "strategy": "magic"}
        )
        assert "error" in result

    def test_manual_missing_content(self, git_repo):
        result = _call(
            "_git_resolve_conflict", {"path": str(git_repo), "file": "f.txt", "strategy": "manual"}
        )
        assert "error" in result

    def test_manual_resolve(self, git_repo):
        (git_repo / "resolved.txt").write_text("<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> b\n")
        subprocess.run(["git", "add", "resolved.txt"], cwd=git_repo, capture_output=True)
        _call(
            "_git_resolve_conflict",
            {
                "path": str(git_repo),
                "file": "resolved.txt",
                "strategy": "manual",
                "merged_content": "merged result\n",
            },
        )
        assert (git_repo / "resolved.txt").read_text() == "merged result\n"
