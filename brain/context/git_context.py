"""Git-aware context provider for SecondBrain.

Provides current branch, recent commits, and staged/unstaged diff as
a ContextSource that can be injected into LLM conversations.

Usage:
    from brain.context.git_context import GitContextProvider
    ctx = GitContextProvider()
    if ctx.is_git_repo():
        summary = ctx.get_summary()
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class GitStatus:
    branch: str
    commit_hash: str
    commit_message: str
    staged_files: tuple[str, ...]
    unstaged_files: tuple[str, ...]
    untracked_files: tuple[str, ...]
    is_dirty: bool


@dataclass(frozen=True)
class GitContextSummary:
    """Structured git context ready for injection into LLM messages."""

    repo_root: Path
    status: GitStatus
    recent_commits: tuple[str, ...]  # last 5 commits as "hash: message" strings
    diff_summary: str  # short diff summary (first 2000 chars of `git diff --stat`)

    def to_context_text(self) -> str:
        """Format as a concise context block for LLM injection."""
        lines = [
            f"Git branch: {self.status.branch}",
            f"Last commit: {self.status.commit_hash[:8]} — {self.status.commit_message}",
        ]
        if self.status.staged_files:
            lines.append(f"Staged: {', '.join(self.status.staged_files[:5])}")
        if self.status.unstaged_files:
            lines.append(f"Modified: {', '.join(self.status.unstaged_files[:5])}")
        if self.recent_commits:
            lines.append("Recent commits:")
            for c in self.recent_commits[:5]:
                lines.append(f"  {c}")
        if self.diff_summary:
            lines.append(f"Diff summary:\n{self.diff_summary[:500]}")
        return "\n".join(lines)


def _run_git(args: list[str], *, cwd: Path, timeout: int = 5) -> str:
    """Run a git command, return stdout or empty string on error."""
    try:
        result = subprocess.run(
            ["git"] + args,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return result.stdout.strip() if result.returncode == 0 else ""
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return ""


class GitContextProvider:
    """Reads git state from the current working directory or a given path."""

    def __init__(self, path: Path | str | None = None) -> None:
        self._path = Path(path) if path else Path.cwd()

    def is_git_repo(self) -> bool:
        """Return True if path is inside a git repository."""
        result = _run_git(["rev-parse", "--git-dir"], cwd=self._path)
        return bool(result)

    def get_repo_root(self) -> Path | None:
        result = _run_git(["rev-parse", "--show-toplevel"], cwd=self._path)
        return Path(result) if result else None

    def get_status(self) -> GitStatus | None:
        if not self.is_git_repo():
            return None
        branch = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=self._path) or "HEAD"
        commit_hash = _run_git(["rev-parse", "HEAD"], cwd=self._path) or ""
        commit_msg = _run_git(["log", "-1", "--pretty=%s"], cwd=self._path) or ""

        # Parse `git status --porcelain`
        status_out = _run_git(["status", "--porcelain"], cwd=self._path)
        staged, unstaged, untracked = [], [], []
        for line in status_out.splitlines():
            if len(line) < 4:
                continue
            xy = line[:2]
            fname = line[3:].strip()
            if xy[0] != " " and xy[0] != "?":
                staged.append(fname)
            if xy[1] == "M" or xy[1] == "D":
                unstaged.append(fname)
            if xy == "??":
                untracked.append(fname)

        return GitStatus(
            branch=branch,
            commit_hash=commit_hash,
            commit_message=commit_msg,
            staged_files=tuple(staged),
            unstaged_files=tuple(unstaged),
            untracked_files=tuple(untracked),
            is_dirty=bool(staged or unstaged),
        )

    def get_recent_commits(self, n: int = 5) -> list[str]:
        out = _run_git(["log", f"-{n}", "--pretty=%h: %s"], cwd=self._path)
        return [line for line in out.splitlines() if line]

    def get_diff_stat(self) -> str:
        return _run_git(["diff", "--stat", "HEAD"], cwd=self._path)[:2000]

    def get_summary(self) -> GitContextSummary | None:
        """Return a full GitContextSummary or None if not a git repo."""
        root = self.get_repo_root()
        if root is None:
            return None
        status = self.get_status()
        if status is None:
            return None
        return GitContextSummary(
            repo_root=root,
            status=status,
            recent_commits=tuple(self.get_recent_commits()),
            diff_summary=self.get_diff_stat(),
        )
