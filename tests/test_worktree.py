"""Tests for brain/agent/worktree.py — git worktree isolation (Arc 7).

Discipline: never destructive. The CM must clean up only when the worktree
is clean; if the user (or agent) left uncommitted changes, the worktree
survives so they can inspect/recover.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from brain.agent.worktree import (
    WorktreeError,
    WorktreeInfo,
    in_worktree,
    with_worktree,
)


def _has_git() -> bool:
    return shutil.which("git") is not None


pytestmark = [
    pytest.mark.skipif(not _has_git(), reason="git not available"),
    pytest.mark.integration,
]


def _git(args: list[str], cwd: Path) -> str:
    return subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True
    ).stdout.strip()


def _bootstrap_repo(root: Path) -> None:
    """Create a fresh git repo with one initial commit on `main`."""
    _git(["init", "-q", "-b", "main"], cwd=root)
    _git(["config", "user.email", "test@example.com"], cwd=root)
    _git(["config", "user.name", "Test"], cwd=root)
    _git(["config", "commit.gpgsign", "false"], cwd=root)
    (root / "README.md").write_text("hi\n", encoding="utf-8")
    _git(["add", "."], cwd=root)
    _git(["commit", "-q", "-m", "init"], cwd=root)


# ---------------------------------------------------------------------------
# with_worktree happy path
# ---------------------------------------------------------------------------


def test_creates_worktree_under_sb_worktrees(tmp_path: Path):
    _bootstrap_repo(tmp_path)
    with with_worktree(tmp_path, "run-001") as info:
        assert isinstance(info, WorktreeInfo)
        assert info.path == tmp_path / ".sb" / "worktrees" / "run-001"
        assert info.path.is_dir()
        # The README from the parent is checked out into the worktree.
        assert (info.path / "README.md").is_file()
        assert info.branch == "sb/worktree/run-001"


def test_branch_is_created_at_specified_run_id(tmp_path: Path):
    _bootstrap_repo(tmp_path)
    with with_worktree(tmp_path, "run-002"):
        branches = _git(["branch", "--list"], cwd=tmp_path)
    assert "sb/worktree/run-002" in branches


def test_worktree_removed_when_clean_on_exit(tmp_path: Path):
    _bootstrap_repo(tmp_path)
    with with_worktree(tmp_path, "run-003") as info:
        path = info.path
    assert not path.exists()


def test_worktree_preserved_when_dirty_on_exit(tmp_path: Path):
    """Non-destructive default: dirty worktree survives the CM exit."""
    _bootstrap_repo(tmp_path)
    with with_worktree(tmp_path, "run-004") as info:
        (info.path / "scratch.txt").write_text("draft", encoding="utf-8")
        path = info.path
    # Must NOT have been removed — user/agent work is preserved.
    assert path.exists()
    assert (path / "scratch.txt").read_text(encoding="utf-8") == "draft"


def test_keep_on_dirty_false_attempts_removal(tmp_path: Path):
    """With keep_on_dirty=False the CM still tries to remove; git refuses
    when there are unsaved changes (no --force is ever used) so the worktree
    may still survive — the key invariant is we never lose data."""
    _bootstrap_repo(tmp_path)
    with with_worktree(tmp_path, "run-005", keep_on_dirty=False) as info:
        (info.path / "scratch.txt").write_text("draft", encoding="utf-8")
        path = info.path
    # Either gone or preserved — never destroyed-with-force.
    if path.exists():
        # data must still be there
        assert (path / "scratch.txt").read_text(encoding="utf-8") == "draft"


def test_main_working_tree_is_unaffected(tmp_path: Path):
    """Edits inside the worktree must not leak into the parent working tree."""
    _bootstrap_repo(tmp_path)
    parent_status_before = _git(["status", "--porcelain"], cwd=tmp_path)
    with with_worktree(tmp_path, "run-006") as info:
        (info.path / "ephemeral.txt").write_text("only in worktree", encoding="utf-8")
        # Parent tree must remain clean.
        parent_status_during = _git(["status", "--porcelain"], cwd=tmp_path)
    parent_status_after = _git(["status", "--porcelain"], cwd=tmp_path)
    assert parent_status_before == ""
    assert parent_status_during == ""
    assert parent_status_after == ""


def test_two_overlapping_worktrees_are_independent(tmp_path: Path):
    """Two overlapping worktrees produce isolated working trees.

    Models the parallel-runs scenario sequentially: open run-A, then while
    it's live, open run-B — each must see its own files only, and edits in
    one must not leak into the other or the parent. (Truly concurrent
    creation across threads in one process is racy on git's worktree
    metadata; in practice parallel `sb agentic run` invocations are
    separate processes, which git handles safely.)
    """
    _bootstrap_repo(tmp_path)
    with with_worktree(tmp_path, "run-a") as a:
        (a.path / "shared.txt").write_text("alpha", encoding="utf-8")
        with with_worktree(tmp_path, "run-b") as b:
            (b.path / "shared.txt").write_text("beta", encoding="utf-8")
            assert (a.path / "shared.txt").read_text(encoding="utf-8") == "alpha"
            assert (b.path / "shared.txt").read_text(encoding="utf-8") == "beta"
            assert not (b.path / "_only_in_a.txt").exists()
        # After run-b exits its CM, run-a is still intact and isolated.
        assert (a.path / "shared.txt").read_text(encoding="utf-8") == "alpha"
    # Parent working tree never saw any of these files.
    assert not (tmp_path / "shared.txt").exists()


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------


def test_non_git_directory_errors(tmp_path: Path):
    with pytest.raises(WorktreeError):
        with with_worktree(tmp_path, "run-007"):
            pass


def test_run_id_collision_errors(tmp_path: Path):
    _bootstrap_repo(tmp_path)
    with with_worktree(tmp_path, "run-008") as info:
        # Pre-create a stale path with the same name — second call must refuse.
        with pytest.raises(WorktreeError):
            with with_worktree(tmp_path, "run-008"):
                pass
        # Cleanup the stale dir before parent CM exits to keep teardown clean.
        # (with_worktree CM uses git worktree remove, which is path-based.)
        assert info.path.exists()


def test_run_id_with_unsafe_chars_is_sanitised(tmp_path: Path):
    _bootstrap_repo(tmp_path)
    with with_worktree(tmp_path, "run id/with..weird/chars") as info:
        # No slashes/colons/spaces should appear in the branch name suffix
        # beyond the leading "sb/worktree/" namespace.
        suffix = info.branch.removeprefix("sb/worktree/")
        assert "/" not in suffix
        assert " " not in suffix


# ---------------------------------------------------------------------------
# in_worktree (chdir variant)
# ---------------------------------------------------------------------------


def test_in_worktree_chdirs_and_restores(tmp_path: Path):
    _bootstrap_repo(tmp_path)
    original = Path.cwd()
    try:
        with in_worktree(tmp_path, "run-009") as info:
            assert Path.cwd().resolve() == info.path.resolve()
        assert Path.cwd() == original
    finally:
        os.chdir(original)


def test_in_worktree_restores_cwd_even_on_exception(tmp_path: Path):
    _bootstrap_repo(tmp_path)
    original = Path.cwd()
    try:
        with pytest.raises(RuntimeError):
            with in_worktree(tmp_path, "run-010"):
                raise RuntimeError("boom")
        assert Path.cwd() == original
    finally:
        os.chdir(original)
