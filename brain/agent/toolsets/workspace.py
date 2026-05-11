"""Virtual workspace tools for the agent tool registry."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from brain.agent.toolsets._output_policy import (
    DEFAULT_LIST_CAP,
    DEFAULT_VIEW_WINDOW,
    cap_entries,
    get_view_cursor,
    set_view_cursor,
    window_file,
)
from brain.runtime import (
    CompositeWorkspaceBackend,
    LocalSessionEnv,
    SessionWorkspaceBackend,
    WorkspaceBackend,
    WorkspaceOperationError,
    WorkspacePathError,
)

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry

_MAX_SEARCH_RESULTS = 100
_MAX_GLOB_RESULTS = 500


def register_workspace_tools(registry: "AgentToolRegistry") -> None:
    """Register virtual workspace tools on an AgentToolRegistry instance."""
    from brain.agent.tools import ToolSpec

    registry.tools["workspace_list"] = ToolSpec(
        name="workspace_list",
        description=(
            "List entries under a virtual workspace path. Use /workspace for the "
            "repo root and /scratch for run-local notes and artifacts."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Virtual path to list, defaulting to /",
                },
                "glob": {
                    "type": "string",
                    "description": "Optional filename glob for direct children, e.g. '*.py'",
                },
            },
        },
        fn=lambda args: _workspace_list(registry, args),
        metadata={
            "tool_family": "workspace",
            "search_aliases": ["list_files", "list_directory", "ls", "workspace"],
        },
    )

    registry.tools["workspace_read"] = ToolSpec(
        name="workspace_read",
        description=(
            "Read a file from /workspace or /scratch with line numbers. Defaults "
            f"to a {DEFAULT_VIEW_WINDOW}-line window and advances a cursor on repeated reads."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Virtual file path to read"},
                "start_line": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "First line to read, 1-based",
                },
                "end_line": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Last line to read, inclusive",
                },
            },
            "required": ["path"],
        },
        fn=lambda args: _workspace_read(registry, args),
        metadata={
            "tool_family": "workspace",
            "search_aliases": ["read_file", "view_file", "cat", "workspace"],
        },
    )

    registry.tools["workspace_write"] = ToolSpec(
        name="workspace_write",
        description=(
            "Write text to a file under /workspace or /scratch. Creates parent "
            "directories as needed. Modes: overwrite, append, create."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Virtual file path to write"},
                "content": {"type": "string", "description": "Content to write"},
                "mode": {
                    "type": "string",
                    "enum": ["overwrite", "append", "create"],
                    "description": "Write mode, defaulting to overwrite",
                },
            },
            "required": ["path", "content"],
        },
        fn=lambda args: _workspace_write(registry, args),
        metadata={
            "tool_family": "workspace",
            "risk_tags": ["write"],
            "search_aliases": ["write_file", "create_file", "save_file", "workspace"],
        },
    )
    registry._write_tools.add("workspace_write")

    registry.tools["workspace_edit"] = ToolSpec(
        name="workspace_edit",
        description=(
            "Edit a file under /workspace or /scratch using exact search-and-replace "
            "or insertion before a 1-based line number."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Virtual file path to edit"},
                "old_string": {
                    "type": "string",
                    "description": "Exact text to replace; omit or pass empty for insert mode",
                },
                "new_string": {"type": "string", "description": "Replacement or inserted text"},
                "replace_all": {
                    "type": "boolean",
                    "description": "Replace all matches instead of requiring a unique match",
                },
                "insert_line": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Insert before this line when old_string is empty",
                },
            },
            "required": ["path", "new_string"],
        },
        fn=lambda args: _workspace_edit(registry, args),
        metadata={
            "tool_family": "workspace",
            "risk_tags": ["write"],
            "search_aliases": ["edit_file", "replace_text", "insert_text", "workspace"],
        },
    )
    registry._write_tools.add("workspace_edit")

    registry.tools["workspace_search"] = ToolSpec(
        name="workspace_search",
        description=(
            "Regex-search files under /workspace or /scratch. Returns matching "
            "virtual paths, line numbers, and optional context lines."
        ),
        parameters={
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Regex pattern to search for"},
                "path": {
                    "type": "string",
                    "description": "Virtual root or subdirectory to search, defaulting to /workspace",  # noqa: E501
                },
                "glob": {
                    "type": "string",
                    "description": "Optional file glob, e.g. '*.py' or 'docs/*.md'",
                },
                "context_lines": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 10,
                    "description": "Lines before and after each match",
                },
                "max_results": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": _MAX_SEARCH_RESULTS,
                    "description": "Maximum matches to return",
                },
                "case_insensitive": {
                    "type": "boolean",
                    "description": "Search without case sensitivity",
                },
            },
            "required": ["pattern"],
        },
        fn=lambda args: _workspace_search(registry, args),
        metadata={
            "tool_family": "workspace",
            "search_aliases": ["grep", "search_files", "find_text", "workspace"],
        },
    )

    registry.tools["workspace_glob"] = ToolSpec(
        name="workspace_glob",
        description="Find files and directories under /workspace or /scratch by glob pattern.",
        parameters={
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": "Glob pattern, e.g. '**/*.py'",
                },
                "path": {
                    "type": "string",
                    "description": "Virtual root or subdirectory to match under",
                },
                "max_results": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": _MAX_GLOB_RESULTS,
                    "description": "Maximum entries to return",
                },
            },
            "required": ["pattern"],
        },
        fn=lambda args: _workspace_glob(registry, args),
        metadata={
            "tool_family": "workspace",
            "search_aliases": ["glob", "match_files", "find_files", "workspace"],
        },
    )


def workspace_backend_for_registry(registry: "AgentToolRegistry") -> WorkspaceBackend:
    """Return the lazily-created workspace backend for this registry."""
    existing = getattr(registry, "_workspace_backend", None)
    if existing is not None:
        return existing

    repo_root = Path(registry.settings.shell_exec.cwd_root).resolve()
    scratch_root = Path(registry.settings.paths.state_dir).resolve() / "agent_workspace" / "scratch"
    backend = CompositeWorkspaceBackend(
        {
            "workspace": SessionWorkspaceBackend(
                LocalSessionEnv(repo_root, create_root=False),
                virtual_root="/workspace",
            ),
            "scratch": SessionWorkspaceBackend(
                LocalSessionEnv(scratch_root, create_root=True),
                virtual_root="/scratch",
            ),
        },
        default_route="workspace",
    )
    setattr(registry, "_workspace_backend", backend)
    return backend


def resolve_workspace_write_path(registry: "AgentToolRegistry", path: str | None) -> Path | None:
    """Resolve a virtual write target to a local path for mutation checkpoints."""
    if not path or not str(path).strip():
        return None
    backend = workspace_backend_for_registry(registry)
    return backend.resolve_local_path(str(path))


def _workspace_list(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    backend = workspace_backend_for_registry(registry)
    path = str(arguments.get("path") or "/")
    try:
        entries = backend.list(path, glob=_optional_string(arguments.get("glob")))
    except Exception as exc:  # noqa: BLE001
        return _error(exc)
    capped = cap_entries([entry.to_dict() for entry in entries], label="entries")
    out: dict[str, Any] = {
        "path": path,
        "entries": capped["items"],
        "total": capped["total"],
        "truncated": capped["truncated"],
    }
    if capped["truncated"]:
        out["hint"] = capped["hint"]
    return out


def _workspace_read(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    backend = workspace_backend_for_registry(registry)
    path = str(arguments.get("path") or "").strip()
    if not path:
        return {"error": "path is required"}
    try:
        content = backend.read_text(path)
    except Exception as exc:  # noqa: BLE001
        return _error(exc)

    start = arguments.get("start_line")
    end = arguments.get("end_line")
    run_context = registry._current_run_context()
    cursor_key = f"workspace:{path}"
    if start is None and end is None:
        cursor = get_view_cursor(run_context, cursor_key)
        if cursor is not None:
            start = cursor
    view = window_file(content, start_line=start, end_line=end)
    if end is None:
        set_view_cursor(run_context, cursor_key, view.get("next_cursor"))

    result: dict[str, Any] = {
        "path": path,
        "content": view["content"],
        "view_start": view["view_start"],
        "view_end": view["view_end"],
        "total_lines": view["total_lines"],
        "truncated": view["truncated"],
        "line_count": max(0, view["view_end"] - view["view_start"] + 1)
        if view["total_lines"]
        else 0,
    }
    if view["truncated"]:
        result["next_cursor"] = view["next_cursor"]
        result["hint"] = view["hint"].replace("read_file", "workspace_read")
    _touch_working_set_file(registry, path, reason="read")
    return result


def _workspace_write(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    backend = workspace_backend_for_registry(registry)
    path = str(arguments.get("path") or "").strip()
    if not path:
        return {"error": "path is required"}
    content = str(arguments.get("content") or "")
    mode = str(arguments.get("mode") or "overwrite")
    try:
        result = backend.write_text(path, content, mode=mode)
    except Exception as exc:  # noqa: BLE001
        return _error(exc)
    _touch_working_set_file(registry, result.path, reason="create" if result.created else "edit")
    return result.to_dict()


def _workspace_edit(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    backend = workspace_backend_for_registry(registry)
    path = str(arguments.get("path") or "").strip()
    if not path:
        return {"error": "path is required"}
    try:
        result = backend.edit_text(
            path,
            old_string=str(arguments.get("old_string") or ""),
            new_string=str(arguments.get("new_string") or ""),
            replace_all=bool(arguments.get("replace_all", False)),
            insert_line=arguments.get("insert_line"),
        )
    except Exception as exc:  # noqa: BLE001
        return _error(exc)
    _touch_working_set_file(registry, result.path, reason="edit")
    return result.to_dict()


def _workspace_search(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    backend = workspace_backend_for_registry(registry)
    pattern = str(arguments.get("pattern") or "").strip()
    if not pattern:
        return {"error": "pattern is required"}
    max_results = min(int(arguments.get("max_results") or 50), _MAX_SEARCH_RESULTS)
    try:
        result = backend.grep(
            pattern,
            path=str(arguments.get("path") or "/workspace"),
            glob=_optional_string(arguments.get("glob")),
            context_lines=min(max(int(arguments.get("context_lines") or 0), 0), 10),
            max_results=max_results,
            case_insensitive=bool(arguments.get("case_insensitive", False)),
        )
    except Exception as exc:  # noqa: BLE001
        return _error(exc)
    payload = result.to_dict()
    for match in payload["matches"]:
        if isinstance(match, dict):
            _touch_working_set_file(registry, str(match.get("path") or ""), reason="match")
    return payload


def _workspace_glob(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    backend = workspace_backend_for_registry(registry)
    pattern = str(arguments.get("pattern") or "").strip()
    if not pattern:
        return {"error": "pattern is required"}
    max_results = min(int(arguments.get("max_results") or DEFAULT_LIST_CAP), _MAX_GLOB_RESULTS)
    try:
        entries = backend.glob(pattern, path=str(arguments.get("path") or "/workspace"))
    except Exception as exc:  # noqa: BLE001
        return _error(exc)
    capped = cap_entries(
        [entry.to_dict() for entry in entries],
        max_n=max_results,
        label="matches",
    )
    out: dict[str, Any] = {
        "pattern": pattern,
        "matches": capped["items"],
        "total": capped["total"],
        "truncated": capped["truncated"],
    }
    if capped["truncated"]:
        out["hint"] = capped["hint"]
    return out


def _touch_working_set_file(
    registry: "AgentToolRegistry", virtual_path: str, *, reason: str
) -> None:
    run_context = registry._current_run_context()
    if run_context is None:
        return
    try:
        local_path = resolve_workspace_write_path(registry, virtual_path)
    except (WorkspacePathError, WorkspaceOperationError, FileNotFoundError):
        local_path = None
    if local_path is None:
        display = virtual_path
    else:
        try:
            display = local_path.relative_to(Path(registry.settings.shell_exec.cwd_root)).as_posix()
        except ValueError:
            display = str(local_path)
    run_context.working_set.touch_file(display, reason=reason)


def _optional_string(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _error(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, (FileExistsError, FileNotFoundError, WorkspacePathError)):
        return {"error": str(exc)}
    if isinstance(exc, WorkspaceOperationError):
        return {"error": str(exc)}
    return {"error": f"{exc.__class__.__name__}: {exc}"}


__all__ = [
    "register_workspace_tools",
    "resolve_workspace_write_path",
    "workspace_backend_for_registry",
]
