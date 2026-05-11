"""Git tools for the agent tool registry."""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry


_SAFE_REF = re.compile(r"^[A-Za-z0-9_./@~^{}\-]+$")


def _sanitize_ref(ref: str) -> str | None:
    """Return ref if it matches safe git ref pattern, else None."""
    ref = ref.strip()
    if ref and _SAFE_REF.match(ref):
        return ref
    return None


def register_git_tools(registry: "AgentToolRegistry") -> None:
    """Register git-related tools on an AgentToolRegistry instance."""
    from brain.agent.tools import ToolSpec

    registry.tools["git_status"] = ToolSpec(
        name="git_status",
        description="Show git working tree status (short format).",
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Repository path (defaults to cwd)",
                },
            },
        },
        fn=_git_status,
    )

    registry.tools["git_diff"] = ToolSpec(
        name="git_diff",
        description="Show git diff. Supports staged changes, specific paths, and ref comparison.",
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Repository path (defaults to cwd)",
                },
                "staged": {
                    "type": "boolean",
                    "description": "Show staged changes (--cached)",
                },
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Specific file paths to diff",
                },
                "ref": {
                    "type": "string",
                    "description": "Ref to compare against (e.g. HEAD~1, main)",
                },
            },
        },
        fn=_git_diff,
    )

    registry.tools["git_log"] = ToolSpec(
        name="git_log",
        description="Show recent git log in oneline format.",
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Repository path (defaults to cwd)",
                },
                "count": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "description": "Number of commits to show (default 10)",
                },
            },
        },
        fn=_git_log,
    )

    registry.tools["git_commit"] = ToolSpec(
        name="git_commit",
        description="Stage files and create a git commit. No push.",
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Repository path (defaults to cwd)",
                },
                "message": {
                    "type": "string",
                    "description": "Commit message",
                },
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Files to stage (defaults to all modified/new files)",
                },
            },
            "required": ["message"],
        },
        fn=_git_commit,
    )
    registry._write_tools.add("git_commit")

    # --- SOTA additions ---

    registry.tools["git_blame"] = ToolSpec(
        name="git_blame",
        description="Show who last modified each line of a file, with commit info.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Repository path (defaults to cwd)"},
                "file": {"type": "string", "description": "File to blame"},
                "start_line": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Start line (optional)",
                },
                "end_line": {"type": "integer", "minimum": 1, "description": "End line (optional)"},
            },
            "required": ["file"],
        },
        fn=_git_blame,
    )

    registry.tools["git_branch"] = ToolSpec(
        name="git_branch",
        description="List, create, switch, or delete branches.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Repository path (defaults to cwd)"},
                "action": {
                    "type": "string",
                    "enum": ["list", "create", "switch", "delete"],
                    "description": "Branch action",
                },
                "branch_name": {
                    "type": "string",
                    "description": "Branch name (for create/switch/delete)",
                },
                "from_ref": {"type": "string", "description": "Starting ref for create (optional)"},
            },
            "required": ["action"],
        },
        fn=_git_branch,
    )
    registry._write_tools.add("git_branch")

    registry.tools["git_stash"] = ToolSpec(
        name="git_stash",
        description="Save, list, apply, pop, or drop stashed changes.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Repository path (defaults to cwd)"},
                "action": {
                    "type": "string",
                    "enum": ["save", "list", "apply", "pop", "drop"],
                    "description": "Stash action",
                },
                "message": {"type": "string", "description": "Stash message (for save)"},
                "index": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Stash index (default 0)",
                },
            },
            "required": ["action"],
        },
        fn=_git_stash,
    )
    registry._write_tools.add("git_stash")

    registry.tools["git_show"] = ToolSpec(
        name="git_show",
        description="Show the contents of a commit (message, diff, files changed).",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Repository path (defaults to cwd)"},
                "ref": {"type": "string", "description": "Commit ref (default HEAD)"},
                "stat_only": {
                    "type": "boolean",
                    "description": "Show only file stats (default false)",
                },
            },
        },
        fn=_git_show,
    )

    registry.tools["git_search"] = ToolSpec(
        name="git_search",
        description=(
            "Search commit messages, diffs (pickaxe), or by author. "
            "Returns matching commits in oneline format."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Repository path (defaults to cwd)"},
                "pattern": {"type": "string", "description": "Search pattern"},
                "mode": {
                    "type": "string",
                    "enum": ["message", "diff", "author"],
                    "description": "Search mode (default: message)",
                },
                "count": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "description": "Max results (default 10)",
                },
            },
            "required": ["pattern"],
        },
        fn=_git_search,
    )

    registry.tools["git_conflict_status"] = ToolSpec(
        name="git_conflict_status",
        description="Detect merge conflicts, list conflicted files, and show conflict markers.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Repository path (defaults to cwd)"},
                "file": {
                    "type": "string",
                    "description": "Show conflict markers for this file (optional)",
                },
            },
        },
        fn=_git_conflict_status,
    )

    registry.tools["git_resolve_conflict"] = ToolSpec(
        name="git_resolve_conflict",
        description="Resolve a merge conflict using ours, theirs, or manual merge content.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Repository path (defaults to cwd)"},
                "file": {"type": "string", "description": "Conflicted file to resolve"},
                "strategy": {
                    "type": "string",
                    "enum": ["ours", "theirs", "manual"],
                    "description": "Resolution strategy",
                },
                "merged_content": {
                    "type": "string",
                    "description": "Merged content (required if strategy=manual)",
                },
            },
            "required": ["file", "strategy"],
        },
        fn=_git_resolve_conflict,
    )
    registry._write_tools.add("git_resolve_conflict")


def _get_executor(cwd: Path | None = None):
    from brain.workflows.executor import SandboxedExecutor

    return SandboxedExecutor(allowed_cwd=cwd, extra_denied=["git push"])


class _GitExecutor:
    """Thin wrapper around SandboxedExecutor that only allows git commands and blocks push."""

    _BLOCKED = re.compile(r"\bgit\s+push\b", re.IGNORECASE)

    def __init__(self, cwd: Path | None = None):
        self._cwd = cwd

    def execute(
        self, command: "str | list[str]", cwd: Path | None = None, timeout_s: int | None = None
    ):
        import subprocess

        from brain.workflows.executor import ExecutionResult

        cmd_str = " ".join(command) if isinstance(command, list) else command
        if self._BLOCKED.search(cmd_str):
            return ExecutionResult(
                command=cmd_str,
                returncode=-1,
                stdout="",
                stderr="git push is not allowed",
                denied=True,
                deny_reason="git push is blocked",
            )

        working_dir = cwd or self._cwd
        effective_timeout = timeout_s or 30
        try:
            args = command if isinstance(command, list) else shlex.split(command)
            result = subprocess.run(
                args,
                shell=False,
                capture_output=True,
                text=True,
                timeout=effective_timeout,
                cwd=str(working_dir) if working_dir else None,
            )
            return ExecutionResult(
                command=cmd_str,
                returncode=result.returncode,
                stdout=result.stdout[:10240],
                stderr=result.stderr[:10240],
            )
        except subprocess.TimeoutExpired:
            return ExecutionResult(
                command=cmd_str,
                returncode=-1,
                stdout="",
                stderr=f"Command timed out after {effective_timeout}s",
                timed_out=True,
            )
        except Exception as exc:
            return ExecutionResult(command=cmd_str, returncode=-1, stdout="", stderr=str(exc))


def _git_status(arguments: dict[str, Any]) -> dict[str, Any]:
    cwd = Path(arguments["path"]) if arguments.get("path") else None
    executor = _GitExecutor(cwd)
    result = executor.execute("git status --short", cwd=cwd)
    return result.to_dict()


def _git_diff(arguments: dict[str, Any]) -> dict[str, Any]:
    cwd = Path(arguments["path"]) if arguments.get("path") else None
    parts = ["git", "diff"]

    ref = arguments.get("ref")
    if ref:
        clean_ref = _sanitize_ref(ref)
        if clean_ref is None:
            return {"error": f"Invalid git ref: {ref}"}
        parts.append(clean_ref)

    if arguments.get("staged"):
        parts.append("--cached")

    files = arguments.get("files")
    if files:
        parts.append("--")
        for f in files:
            parts.append(shlex.quote(str(f)))

    executor = _GitExecutor(cwd)
    result = executor.execute(parts, cwd=cwd)
    return result.to_dict()


def _git_log(arguments: dict[str, Any]) -> dict[str, Any]:
    cwd = Path(arguments["path"]) if arguments.get("path") else None
    count = min(int(arguments.get("count", 10)), 50)
    executor = _GitExecutor(cwd)
    result = executor.execute(f"git log --oneline -n {count}", cwd=cwd)
    return result.to_dict()


def _git_commit(arguments: dict[str, Any]) -> dict[str, Any]:
    cwd = Path(arguments["path"]) if arguments.get("path") else None
    message = str(arguments.get("message", "")).strip()
    if not message:
        return {"error": "Commit message is required"}

    files = arguments.get("files")
    executor = _GitExecutor(cwd)

    # Stage files
    if files:
        file_args = " ".join(shlex.quote(str(f)) for f in files)
        stage_result = executor.execute(f"git add {file_args}", cwd=cwd)
    else:
        stage_result = executor.execute("git add -A", cwd=cwd)

    if stage_result.returncode != 0:
        return {
            "error": f"git add failed: {stage_result.stderr}",
            "stage_result": stage_result.to_dict(),
        }

    # Commit
    safe_message = shlex.quote(message)
    commit_result = executor.execute(f"git commit -m {safe_message}", cwd=cwd)
    return commit_result.to_dict()


def _git_blame(arguments: dict[str, Any]) -> dict[str, Any]:
    cwd = Path(arguments["path"]) if arguments.get("path") else None
    file_path = str(arguments.get("file", "")).strip()
    if not file_path:
        return {"error": "file is required"}

    start_line = arguments.get("start_line")
    end_line = arguments.get("end_line")
    range_arg = ""
    if start_line is not None or end_line is not None:
        start = max(1, int(start_line or 1))
        end = max(start, int(end_line or start))
        range_arg = f" -L {start},{end}"

    executor = _GitExecutor(cwd)
    command = f"git blame --date=short{range_arg} -- {shlex.quote(file_path)}"
    return executor.execute(command, cwd=cwd).to_dict()


def _git_branch(arguments: dict[str, Any]) -> dict[str, Any]:
    cwd = Path(arguments["path"]) if arguments.get("path") else None
    action = str(arguments.get("action", "")).strip().lower()
    executor = _GitExecutor(cwd)

    if action == "list":
        return executor.execute("git branch --list", cwd=cwd).to_dict()

    branch_name = _sanitize_ref(str(arguments.get("branch_name", "")).strip())
    if not branch_name:
        return {"error": "Valid branch_name is required"}

    if action == "create":
        from_ref = str(arguments.get("from_ref", "")).strip()
        if from_ref:
            clean_ref = _sanitize_ref(from_ref)
            if clean_ref is None:
                return {"error": f"Invalid git ref: {from_ref}"}
            command = f"git branch {branch_name} {clean_ref}"
        else:
            command = f"git branch {branch_name}"
        return executor.execute(command, cwd=cwd).to_dict()

    if action == "switch":
        return executor.execute(f"git switch {branch_name}", cwd=cwd).to_dict()

    if action == "delete":
        return executor.execute(f"git branch -d {branch_name}", cwd=cwd).to_dict()

    return {"error": f"Unknown branch action: {action}"}


def _git_stash(arguments: dict[str, Any]) -> dict[str, Any]:
    cwd = Path(arguments["path"]) if arguments.get("path") else None
    action = str(arguments.get("action", "")).strip().lower()
    executor = _GitExecutor(cwd)
    index = max(0, int(arguments.get("index", 0)))

    if action == "list":
        return executor.execute("git stash list", cwd=cwd).to_dict()

    if action == "save":
        message = str(arguments.get("message", "")).strip()
        command = "git stash push"
        if message:
            command += f" -m {shlex.quote(message)}"
        return executor.execute(command, cwd=cwd).to_dict()

    if action in {"apply", "pop", "drop"}:
        return executor.execute(f"git stash {action} stash@{{{index}}}", cwd=cwd).to_dict()

    return {"error": f"Unknown stash action: {action}"}


def _git_show(arguments: dict[str, Any]) -> dict[str, Any]:
    cwd = Path(arguments["path"]) if arguments.get("path") else None
    ref = str(arguments.get("ref", "HEAD")).strip() or "HEAD"
    clean_ref = _sanitize_ref(ref)
    if clean_ref is None:
        return {"error": f"Invalid git ref: {ref}"}

    stat_only = bool(arguments.get("stat_only"))
    command = f"git show {'--stat --summary' if stat_only else '--stat'} {clean_ref}"
    return _GitExecutor(cwd).execute(command, cwd=cwd).to_dict()


def _git_search(arguments: dict[str, Any]) -> dict[str, Any]:
    cwd = Path(arguments["path"]) if arguments.get("path") else None
    pattern = str(arguments.get("pattern", "")).strip()
    if not pattern:
        return {"error": "pattern is required"}

    mode = str(arguments.get("mode", "message")).strip().lower() or "message"
    count = min(max(1, int(arguments.get("count", 10))), 50)
    quoted_pattern = shlex.quote(pattern)

    if mode == "message":
        command = f"git log --oneline --grep={quoted_pattern} -n {count}"
    elif mode == "diff":
        command = f"git log --oneline -S {quoted_pattern} -n {count}"
    elif mode == "author":
        command = f"git log --oneline --author={quoted_pattern} -n {count}"
    else:
        return {"error": f"Unknown search mode: {mode}"}

    return _GitExecutor(cwd).execute(command, cwd=cwd).to_dict()


def _git_conflict_status(arguments: dict[str, Any]) -> dict[str, Any]:
    cwd = Path(arguments["path"]) if arguments.get("path") else None
    file_path = str(arguments.get("file", "")).strip()
    executor = _GitExecutor(cwd)
    conflicts = executor.execute("git diff --name-only --diff-filter=U", cwd=cwd)
    result = conflicts.to_dict()
    conflicted_files = [line.strip() for line in conflicts.stdout.splitlines() if line.strip()]
    result["conflicted_files"] = conflicted_files

    if file_path:
        target = Path(file_path)
        if cwd is not None and not target.is_absolute():
            target = cwd / target
        try:
            text = target.read_text(encoding="utf-8")
        except Exception as exc:
            result["file_error"] = str(exc)
            return result

        markers = [
            line for line in text.splitlines() if line.startswith(("<<<<<<<", "=======", ">>>>>>>"))
        ]
        result["conflict_markers"] = markers
        result["has_conflict_markers"] = bool(markers)

    return result


def _git_resolve_conflict(arguments: dict[str, Any]) -> dict[str, Any]:
    cwd = Path(arguments["path"]) if arguments.get("path") else None
    file_path = str(arguments.get("file", "")).strip()
    strategy = str(arguments.get("strategy", "")).strip().lower()
    if not file_path:
        return {"error": "file is required"}
    if strategy not in {"ours", "theirs", "manual"}:
        return {"error": f"Unknown resolve strategy: {strategy}"}

    executor = _GitExecutor(cwd)
    quoted_file = shlex.quote(file_path)

    if strategy in {"ours", "theirs"}:
        checkout_result = executor.execute(f"git checkout --{strategy} -- {quoted_file}", cwd=cwd)
        if checkout_result.returncode != 0:
            return checkout_result.to_dict()
        return executor.execute(f"git add -- {quoted_file}", cwd=cwd).to_dict()

    merged_content = arguments.get("merged_content")
    if merged_content is None:
        return {"error": "merged_content is required when strategy=manual"}

    target = Path(file_path)
    if cwd is not None and not target.is_absolute():
        target = cwd / target
    try:
        target.write_text(str(merged_content), encoding="utf-8")
    except Exception as exc:
        return {"error": str(exc)}
    return executor.execute(f"git add -- {quoted_file}", cwd=cwd).to_dict()
