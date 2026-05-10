"""Git-worktree isolation for agentic runs.

The harness article's lesson: parallel agent runs that share a working tree
will step on each other's edits. A `git worktree` gives each run its own
checked-out copy of the repo, sharing the underlying object DB so creation is
cheap.

Public API:
    with_worktree(repo_root, run_id, *, base_branch=None) -> ContextManager[Path]

The context manager:
- creates ``<repo_root>/.sb/worktrees/<run_id>`` via ``git worktree add -b``
- yields the worktree path
- on exit, runs ``git worktree remove`` (without ``--force``) so any uncommitted
  edits remain recoverable. The branch itself is preserved.

Never destructive: if the worktree has dirty state at exit, removal is skipped
and the user can clean it up by hand.
"""

from __future__ import annotations

import os
import re
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional


_SAFE_RUN_ID = re.compile(r"[^A-Za-z0-9._\-]+")


@dataclass(frozen=True)
class WorktreeInfo:
    """What ``with_worktree`` actually created."""

    path: Path
    branch: str
    base: str


class WorktreeError(RuntimeError):
    """Raised when worktree creation fails (not present in repo, git missing, etc.)."""


def _git(repo_root: Path, args: list[str]) -> str:
    """Run a git subcommand inside *repo_root*. Raises WorktreeError on failure."""
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise WorktreeError(f"git binary not found: {exc}") from exc
    if proc.returncode != 0:
        raise WorktreeError(
            f"git {' '.join(args)} failed (rc={proc.returncode}): "
            f"{(proc.stderr or proc.stdout).strip()}"
        )
    return proc.stdout.strip()


def _git_quiet(repo_root: Path, args: list[str]) -> tuple[int, str]:
    """Run a git subcommand without raising; returns (rc, combined output)."""
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return 127, "git not found"
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def _current_branch(repo_root: Path) -> Optional[str]:
    rc, out = _git_quiet(repo_root, ["symbolic-ref", "--quiet", "--short", "HEAD"])
    if rc != 0 or not out:
        return None
    return out


def _safe_branch_segment(run_id: str) -> str:
    """Sanitise *run_id* for use in a git ref/branch name.

    Git rejects refs containing ``..``, leading/trailing ``.``, etc. — see
    ``man git check-ref-format``. We collapse runs of unsafe characters to a
    single ``-`` and additionally collapse any ``..`` sequence introduced by
    the original input.
    """
    cleaned = _SAFE_RUN_ID.sub("-", run_id)
    while ".." in cleaned:
        cleaned = cleaned.replace("..", ".")
    cleaned = cleaned.strip("-._") or "session"
    return cleaned[:80]


def _ensure_excluded(repo_root: Path) -> None:
    """Append ``.sb/worktrees/`` to ``.git/info/exclude`` if not already present.

    Keeps worktree subdirectories invisible to ``git status`` in the parent
    working tree, without modifying the tracked .gitignore.
    """
    rc, git_dir = _git_quiet(repo_root, ["rev-parse", "--git-common-dir"])
    if rc != 0 or not git_dir:
        return
    exclude_path = (
        (Path(git_dir) if Path(git_dir).is_absolute() else repo_root / git_dir) / "info" / "exclude"
    )
    try:
        exclude_path.parent.mkdir(parents=True, exist_ok=True)
        existing = exclude_path.read_text(encoding="utf-8") if exclude_path.exists() else ""
        if ".sb/worktrees/" in existing:
            return
        with open(exclude_path, "a", encoding="utf-8") as f:
            if existing and not existing.endswith("\n"):
                f.write("\n")
            f.write(
                "# added by brain.agent.worktree — keep agent worktrees out of parent git status\n"
            )
            f.write(".sb/worktrees/\n")
    except OSError:
        # Best-effort; if exclude can't be written we still create the worktree.
        pass


def _is_worktree_clean(worktree_path: Path) -> bool:
    rc, out = _git_quiet(worktree_path, ["status", "--porcelain"])
    return rc == 0 and out == ""


@contextmanager
def with_worktree(
    repo_root: Path,
    run_id: str,
    *,
    base_branch: Optional[str] = None,
    keep_on_dirty: bool = True,
) -> Iterator[WorktreeInfo]:
    """Yield an isolated git worktree for an agentic run.

    Args:
        repo_root: the existing git repo to fork off of.
        run_id: identifier for the session — used in the branch + dir name.
        base_branch: branch (or ref) to fork from; defaults to the current HEAD
            branch (falls back to ``HEAD`` for detached state).
        keep_on_dirty: when True (default), if the worktree has uncommitted
            changes at exit time, removal is skipped so the user can recover.
            When False, the worktree is removed regardless (still without
            ``--force``, so non-trivially dirty states will still error out).
    """
    repo_root = Path(repo_root).resolve()
    if (
        not (repo_root / ".git").exists()
        and not _git_quiet(repo_root, ["rev-parse", "--git-dir"])[0] == 0
    ):
        raise WorktreeError(f"not a git repo: {repo_root}")

    _ensure_excluded(repo_root)
    worktree_root = repo_root / ".sb" / "worktrees"
    worktree_root.mkdir(parents=True, exist_ok=True)
    target = worktree_root / _safe_branch_segment(run_id)
    if target.exists():
        raise WorktreeError(f"worktree path already exists: {target}")

    branch = f"sb/worktree/{_safe_branch_segment(run_id)}"
    base = base_branch or _current_branch(repo_root) or "HEAD"

    _git(repo_root, ["worktree", "add", "-b", branch, str(target), base])

    try:
        yield WorktreeInfo(path=target, branch=branch, base=base)
    finally:
        if keep_on_dirty and not _is_worktree_clean(target):
            # Leave the worktree alone — user can inspect / commit / discard.
            return
        # Best-effort removal. NEVER use --force; if git refuses we surface
        # the error message but don't raise from inside __exit__.
        _git_quiet(repo_root, ["worktree", "remove", str(target)])


@contextmanager
def in_worktree(
    repo_root: Path,
    run_id: str,
    *,
    base_branch: Optional[str] = None,
    keep_on_dirty: bool = True,
) -> Iterator[WorktreeInfo]:
    """Like :func:`with_worktree` but also chdirs into the worktree for the duration."""
    with with_worktree(
        repo_root, run_id, base_branch=base_branch, keep_on_dirty=keep_on_dirty
    ) as info:
        prev = Path.cwd()
        os.chdir(info.path)
        try:
            yield info
        finally:
            os.chdir(prev)
