"""Safe git/worktree helpers for autotune candidate execution."""

from __future__ import annotations

import difflib
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class WorkspaceHandle:
    path: Path
    base_ref: str
    dry_run: bool
    branch: str | None = None


@dataclass(frozen=True)
class DiffStats:
    files_touched: list[str]
    lines_added: int
    lines_removed: int
    diff_text: str


class GitOps:
    """Encapsulate the bounded git operations used by autotune."""

    def __init__(self, repo_root: Path):
        self.repo_root = Path(repo_root).resolve()

    def git_root(self) -> str | None:
        try:
            return self._run(
                ["git", "-C", str(self.repo_root), "rev-parse", "--show-toplevel"]
            ).stdout.strip()
        except RuntimeError:
            return None

    def current_commit(self) -> str:
        return self._run(["git", "-C", str(self.repo_root), "rev-parse", "HEAD"]).stdout.strip()

    def current_branch(self) -> str | None:
        result = self._run(["git", "-C", str(self.repo_root), "rev-parse", "--abbrev-ref", "HEAD"])
        branch = result.stdout.strip()
        return None if branch == "HEAD" else branch

    def is_clean(self) -> bool:
        result = self._run(["git", "-C", str(self.repo_root), "status", "--short"])
        return not result.stdout.strip()

    def ensure_clean(self) -> None:
        if not self.is_clean():
            raise RuntimeError("git working tree must be clean before autotune runs")

    def create_workspace(
        self, *, lane: str, run_id: str, base_ref: str, dry_run: bool
    ) -> WorkspaceHandle:
        prefix = f"sb-autotune-{lane.replace('/', '-')}-{run_id[:12]}-"
        temp_dir = Path(tempfile.mkdtemp(prefix=prefix, dir="/tmp"))
        if dry_run:
            shutil.rmtree(temp_dir)
            copy_root = Path(tempfile.mkdtemp(prefix=prefix, dir="/tmp"))
            shutil.copytree(
                self.repo_root,
                copy_root,
                dirs_exist_ok=True,
                ignore=shutil.ignore_patterns(
                    ".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache"
                ),
            )
            return WorkspaceHandle(path=copy_root, base_ref=base_ref, dry_run=True, branch=None)

        self._run(
            [
                "git",
                "-C",
                str(self.repo_root),
                "worktree",
                "add",
                "--detach",
                str(temp_dir),
                base_ref,
            ]
        )
        return WorkspaceHandle(path=temp_dir, base_ref=base_ref, dry_run=False, branch=None)

    def commit_workspace(self, workspace: WorkspaceHandle, *, message: str) -> str:
        if workspace.dry_run:
            return f"dryrun:{workspace.base_ref}"
        self._run(["git", "-C", str(workspace.path), "add", "-A"])
        self._run(["git", "-C", str(workspace.path), "commit", "-m", message])
        return self._run(["git", "-C", str(workspace.path), "rev-parse", "HEAD"]).stdout.strip()

    def create_branch(self, *, branch_name: str, commit: str) -> None:
        self._run(["git", "-C", str(self.repo_root), "branch", "-f", branch_name, commit])

    def collect_diff(self, *, workspace: WorkspaceHandle, files: list[str]) -> DiffStats:
        if workspace.dry_run:
            return self._collect_diff_from_files(
                base_root=self.repo_root, workspace_root=workspace.path, files=files
            )

        diff_text = self._run(
            [
                "git",
                "-C",
                str(workspace.path),
                "diff",
                "--no-ext-diff",
                f"{workspace.base_ref}..HEAD",
            ]
        ).stdout
        files_touched = [
            item
            for item in self._run(
                [
                    "git",
                    "-C",
                    str(workspace.path),
                    "diff",
                    "--name-only",
                    f"{workspace.base_ref}..HEAD",
                ]
            ).stdout.splitlines()
            if item.strip()
        ]
        lines_added = 0
        lines_removed = 0
        numstat = self._run(
            ["git", "-C", str(workspace.path), "diff", "--numstat", f"{workspace.base_ref}..HEAD"]
        ).stdout.splitlines()
        for row in numstat:
            parts = row.split("\t")
            if len(parts) < 2:
                continue
            try:
                lines_added += int(parts[0])
                lines_removed += int(parts[1])
            except ValueError:
                continue
        return DiffStats(
            files_touched=files_touched,
            lines_added=lines_added,
            lines_removed=lines_removed,
            diff_text=diff_text,
        )

    def cleanup_workspace(self, workspace: WorkspaceHandle) -> None:
        if workspace.dry_run:
            shutil.rmtree(workspace.path, ignore_errors=True)
            return
        try:
            self._run(
                [
                    "git",
                    "-C",
                    str(self.repo_root),
                    "worktree",
                    "remove",
                    "--force",
                    str(workspace.path),
                ]
            )
        finally:
            shutil.rmtree(workspace.path, ignore_errors=True)

    @staticmethod
    def branch_name(*, lane: str, run_id: str) -> str:
        return f"autotune/{lane}/cand-{run_id}"

    def list_worktrees(self) -> list[dict[str, str | bool]]:
        result = self._run(
            ["git", "-C", str(self.repo_root), "worktree", "list", "--porcelain"]
        ).stdout
        entries: list[dict[str, str | bool]] = []
        current: dict[str, str | bool] = {}
        for line in result.splitlines():
            if not line.strip():
                if current:
                    entries.append(current)
                    current = {}
                continue
            if line == "detached":
                current["detached"] = True
                continue
            key, _, value = line.partition(" ")
            current[key] = value
        if current:
            entries.append(current)
        return entries

    def _collect_diff_from_files(
        self, *, base_root: Path, workspace_root: Path, files: list[str]
    ) -> DiffStats:
        diff_parts: list[str] = []
        files_touched: list[str] = []
        lines_added = 0
        lines_removed = 0
        for rel_path in files:
            base_text = (
                (base_root / rel_path).read_text(encoding="utf-8")
                if (base_root / rel_path).exists()
                else ""
            )
            new_text = (
                (workspace_root / rel_path).read_text(encoding="utf-8")
                if (workspace_root / rel_path).exists()
                else ""
            )
            if base_text == new_text:
                continue
            files_touched.append(rel_path)
            diff_lines = list(
                difflib.unified_diff(
                    base_text.splitlines(keepends=True),
                    new_text.splitlines(keepends=True),
                    fromfile=f"a/{rel_path}",
                    tofile=f"b/{rel_path}",
                )
            )
            for line in diff_lines:
                if line.startswith("+") and not line.startswith("+++"):
                    lines_added += 1
                elif line.startswith("-") and not line.startswith("---"):
                    lines_removed += 1
            diff_parts.append("".join(diff_lines))
        return DiffStats(
            files_touched=files_touched,
            lines_added=lines_added,
            lines_removed=lines_removed,
            diff_text="\n".join(part for part in diff_parts if part),
        )

    @staticmethod
    def _run(args: list[str]) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(args, capture_output=True, text=True)
        if result.returncode != 0:
            stderr = (result.stderr or result.stdout or "git command failed").strip()
            raise RuntimeError(stderr)
        return result
