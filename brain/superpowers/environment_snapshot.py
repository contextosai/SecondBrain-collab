"""Bounded environment snapshot for external coding workers."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class EnvironmentSnapshot:
    """Compact worker-orientation payload."""

    payload: dict[str, Any]
    text: str
    truncated: bool = False


def build_environment_snapshot(
    cwd: str | Path | None = None,
    *,
    max_chars: int = 4_000,
) -> EnvironmentSnapshot:
    """Return a read-only snapshot of the local coding environment."""
    root = Path(cwd or Path.cwd()).expanduser().resolve()
    git_root = _git(root, ["rev-parse", "--show-toplevel"])
    repo_root = Path(git_root).resolve() if git_root else root
    branch = _git(repo_root, ["branch", "--show-current"]) or _git(
        repo_root, ["rev-parse", "--short", "HEAD"]
    )
    status_lines = (_git(repo_root, ["status", "--short", "-uno"]) or "").splitlines()
    package_managers = _detect_package_managers(repo_root)
    validation_commands = _validation_commands(repo_root, package_managers)
    docs = _key_docs(repo_root)
    tools = {
        name: bool(shutil.which(name))
        for name in ("git", "python3", "uv", "pytest", "ruff", "node", "npm", "claude", "codex")
    }
    payload = {
        "cwd": str(root),
        "repo_root": str(repo_root),
        "git": {
            "is_repo": bool(git_root),
            "branch": branch or "",
            "dirty_count": len(status_lines),
            "status_sample": status_lines[:12],
        },
        "package_managers": package_managers,
        "available_tools": tools,
        "validation_commands": validation_commands,
        "key_docs": docs,
    }
    text = _render(payload)
    truncated = len(text) > max_chars
    if truncated:
        text = text[: max(1, max_chars - 32)].rstrip() + "\n... snapshot truncated ..."
    return EnvironmentSnapshot(payload=payload, text=text, truncated=truncated)


def _git(cwd: Path, args: list[str]) -> str:
    if not shutil.which("git"):
        return ""
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except Exception:
        return ""
    if proc.returncode != 0:
        return ""
    return (proc.stdout or "").strip()


def _detect_package_managers(root: Path) -> list[str]:
    managers: list[str] = []
    markers = {
        "uv": ("uv.lock", "pyproject.toml"),
        "npm": ("package.json",),
        "make": ("Makefile", "makefile"),
        "xcodebuild": ("*.xcodeproj", "*.xcworkspace"),
    }
    for manager, patterns in markers.items():
        if any(_exists(root, pattern) for pattern in patterns):
            managers.append(manager)
    return managers


def _validation_commands(root: Path, managers: list[str]) -> list[str]:
    commands: list[str] = []
    if "uv" in managers or (root / "pyproject.toml").exists():
        commands.extend(["uv run ruff format --check .", "uv run ruff check ."])
        commands.append(".venv/bin/python -m pytest -q")
    if "npm" in managers:
        commands.extend(["npm run test", "npm run build"])
    if "make" in managers:
        commands.append("make test")
    return commands[:8]


def _key_docs(root: Path) -> list[str]:
    candidates = [
        "AGENTS.md",
        "docs/INDEX.md",
        "docs/contributor/quickstart.md",
        "docs/contributor/component-test-entrypoints.md",
        "docs/testing_strategy.md",
    ]
    return [item for item in candidates if (root / item).exists()]


def _exists(root: Path, pattern: str) -> bool:
    if any(token in pattern for token in "*?["):
        return any(root.glob(pattern))
    return (root / pattern).exists()


def _render(payload: dict[str, Any]) -> str:
    git = dict(payload.get("git") or {})
    lines = [
        "# Environment Snapshot",
        f"- cwd: {payload.get('cwd')}",
        f"- repo_root: {payload.get('repo_root')}",
        f"- git_repo: {git.get('is_repo')}",
        f"- git_branch: {git.get('branch') or 'unknown'}",
        f"- dirty_files: {git.get('dirty_count', 0)}",
    ]
    status_sample = git.get("status_sample") or []
    if status_sample:
        lines.append("- git_status_sample:")
        lines.extend(f"  - {line}" for line in status_sample[:12])
    managers = payload.get("package_managers") or []
    lines.append("- package_managers: " + (", ".join(managers) if managers else "none detected"))
    tools = dict(payload.get("available_tools") or {})
    available = [name for name, present in sorted(tools.items()) if present]
    lines.append("- available_tools: " + (", ".join(available) if available else "none detected"))
    commands = payload.get("validation_commands") or []
    if commands:
        lines.append("- validation_commands:")
        lines.extend(f"  - {command}" for command in commands)
    docs = payload.get("key_docs") or []
    if docs:
        lines.append("- key_docs:")
        lines.extend(f"  - {doc}" for doc in docs)
    return "\n".join(lines)
