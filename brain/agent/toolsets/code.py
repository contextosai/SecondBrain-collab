"""Code tools for the agent tool registry."""

from __future__ import annotations

import ast
import re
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
from brain.policies import PermissionMode

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry

_MAX_GREP_RESULTS = 50
_MAX_OUTPUT_BYTES = 10240
_MAX_CONTEXT_CHARS = 12000
_SUPERPOWER_TOOL_TIMEOUT_S = 20
_SUPERPOWER_FALLBACK_TOOL_FAMILY = "internal_code_tools"


def register_code_tools(registry: "AgentToolRegistry") -> None:
    """Register code-related tools on an AgentToolRegistry instance."""
    from brain.agent.tools import ToolSpec

    registry.tools["read_file"] = ToolSpec(
        name="read_file",
        description=(
            "Read a file with line numbers prepended to every line. Defaults to a "
            f"{DEFAULT_VIEW_WINDOW}-line window from line 1 (or the per-session "
            "cursor if you read the same file again with no range). Pass explicit "
            "start_line/end_line to jump to or fetch an exact range without truncation."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to the file to read"},
                "start_line": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "First line to read (1-based, optional)",
                },
                "end_line": {
                    "type": "integer",
                    "minimum": 1,
                    "description": (
                        "Last line to read (inclusive, optional). Pass this to "
                        "request an exact range with no truncation."
                    ),
                },
            },
            "required": ["path"],
        },
        fn=lambda args: _read_file(args, registry),
    )

    registry.tools["list_directory"] = ToolSpec(
        name="list_directory",
        description="List files and directories with optional glob filter.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Directory path to list"},
                "glob": {
                    "type": "string",
                    "description": "Optional glob pattern to filter entries (e.g. '*.py')",
                },
            },
            "required": ["path"],
        },
        fn=_list_directory,
    )

    registry.tools["write_file"] = ToolSpec(
        name="write_file",
        description=(
            "Write content to a file. Creates parent directories as needed. "
            "For .py files, the post-write content is parsed with ast; if it fails, "
            "the prior contents are restored and a structured error is returned. "
            "Pass bypass_syntax_check=true for intentional partial writes."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path to write to"},
                "content": {"type": "string", "description": "Content to write"},
                "mode": {
                    "type": "string",
                    "enum": ["overwrite", "append", "create"],
                    "description": "Write mode: overwrite, append, or create (fail if exists)",
                },
                "bypass_syntax_check": {
                    "type": "boolean",
                    "description": (
                        "Skip the post-write syntax check (default false). Use only "
                        "for deliberately incomplete or template content."
                    ),
                },
            },
            "required": ["path", "content"],
        },
        fn=lambda args: _write_file(args, registry),
    )
    registry._write_tools.add("write_file")

    registry.tools["edit_file"] = ToolSpec(
        name="edit_file",
        description=(
            "Surgical search-and-replace file editing. "
            "Provide old_string and new_string to replace exact text. "
            "Errors if old_string matches multiple locations unless replace_all=true. "
            "For line insertion, leave old_string empty and set insert_line. "
            "For .py files, the result is parsed with ast; on syntax error the file "
            "is reverted and a structured error is returned. Pass "
            "bypass_syntax_check=true for intentional partial edits."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to the file to edit"},
                "old_string": {
                    "type": "string",
                    "description": "Exact text to find and replace (empty for insert mode)",
                },
                "new_string": {
                    "type": "string",
                    "description": "Replacement text",
                },
                "replace_all": {
                    "type": "boolean",
                    "description": "Replace all occurrences (default false)",
                },
                "insert_line": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Line number to insert new_string before (insert mode, requires empty old_string)",  # noqa: E501
                },
                "bypass_syntax_check": {
                    "type": "boolean",
                    "description": (
                        "Skip the post-edit syntax check (default false). Use only "
                        "for deliberately incomplete intermediate edits."
                    ),
                },
            },
            "required": ["path", "new_string"],
        },
        fn=lambda args: _edit_file(args, registry),
    )
    registry._write_tools.add("edit_file")

    registry.tools["analyze_code"] = ToolSpec(
        name="analyze_code",
        description="AST-based code structure analysis: functions, classes, imports, complexity.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to the source file to analyze"},
            },
            "required": ["path"],
        },
        fn=lambda args: _analyze_code(args, registry),
    )

    # --- SOTA additions ---

    registry.tools["grep_codebase"] = ToolSpec(
        name="grep_codebase",
        description=(
            "Regex search across files with glob filtering, context lines, and match counts. "
            "Returns structured matches with file, line number, content, and surrounding context."
        ),
        parameters={
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Regex pattern to search for"},
                "path": {
                    "type": "string",
                    "description": "Root directory to search (defaults to cwd)",
                },
                "glob": {
                    "type": "string",
                    "description": "Glob pattern to filter files (e.g. '*.py')",
                },
                "context_lines": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 10,
                    "description": "Lines of context before and after each match (default 2)",
                },
                "max_results": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "description": "Maximum matches to return (default 50)",
                },
                "case_insensitive": {
                    "type": "boolean",
                    "description": "Case-insensitive search (default false)",
                },
            },
            "required": ["pattern"],
        },
        fn=lambda args: _grep_codebase(args, registry),
    )

    registry.tools["find_references"] = ToolSpec(
        name="find_references",
        description=(
            "Find all references to a symbol (function, class, variable) across the project. "
            "Uses AST analysis for Python files; falls back to regex for other languages."
        ),
        parameters={
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "Symbol name to find references for"},
                "path": {"type": "string", "description": "Project root path (defaults to cwd)"},
            },
            "required": ["symbol"],
        },
        fn=lambda args: _find_references(args, registry),
    )

    registry.tools["find_definition"] = ToolSpec(
        name="find_definition",
        description=(
            "Jump to the definition of a symbol (function, class, variable). "
            "Like 'Go to Definition' in an IDE. Uses AST for Python."
        ),
        parameters={
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "Symbol name to find definition of"},
                "path": {"type": "string", "description": "Project root path (defaults to cwd)"},
            },
            "required": ["symbol"],
        },
        fn=lambda args: _find_definition(args, registry),
    )

    registry.tools["analyze_dependencies"] = ToolSpec(
        name="analyze_dependencies",
        description=(
            "Analyze project import/dependency graph. Detects circular dependencies, "
            "unused imports, and lists internal vs external dependencies."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Project root path (defaults to cwd)"},
            },
        },
        fn=lambda args: _analyze_dependencies(args, registry),
    )

    registry.tools["codebase_status"] = ToolSpec(
        name="codebase_status",
        description="Show codebase index statistics for the current repo.",
        parameters={"type": "object", "properties": {}},
        fn=lambda args: _codebase_status(args, registry),
    )

    registry.tools["codebase_search"] = ToolSpec(
        name="codebase_search",
        description="Search the indexed codebase by symbol name or qualified name.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Substring to search for"},
                "kind": {
                    "type": "string",
                    "description": "Optional symbol kind filter (class, function, method, ...)",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Maximum results to return (default 25)",
                },
            },
            "required": ["query"],
        },
        fn=lambda args: _codebase_search(args, registry),
    )

    registry.tools["codebase_context"] = ToolSpec(
        name="codebase_context",
        description="Build a repository context briefing from the indexed codebase.",
        parameters={
            "type": "object",
            "properties": {
                "focus": {
                    "type": "string",
                    "description": "Optional module/path substring filter",
                },
                "max_packages": {"type": "integer", "minimum": 1, "maximum": 50},
                "samples_per_package": {"type": "integer", "minimum": 1, "maximum": 20},
                "max_top_modules": {"type": "integer", "minimum": 1, "maximum": 50},
                "recent_commits": {"type": "integer", "minimum": 0, "maximum": 50},
            },
        },
        fn=lambda args: _codebase_context(args, registry),
    )

    registry.tools["codebase_working_set"] = ToolSpec(
        name="codebase_working_set",
        description="Return the current run working set, optionally enriched from the codebase index.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "enrich": {
                    "type": "boolean",
                    "description": "Join working-set entries against the codebase index (default true)",  # noqa: E501
                },
                "markdown": {
                    "type": "boolean",
                    "description": "Include compact markdown rendering",
                },
                "symbols_per_file": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                    "description": "Public symbols per file when enriching (default 6)",
                },
            },
        },
        fn=lambda args: _codebase_working_set(args, registry),
    )

    registry.tools["codebase_lsp_servers"] = ToolSpec(
        name="codebase_lsp_servers",
        description="List installed LSP servers detected on PATH.",
        parameters={
            "type": "object",
            "properties": {
                "language": {"type": "string", "description": "Optional language filter"},
            },
        },
        fn=lambda args: _codebase_lsp_servers(args, registry),
    )

    registry.tools["codebase_lsp_symbols"] = ToolSpec(
        name="codebase_lsp_symbols",
        description="Fetch symbols for a file via the best available LSP server.",
        parameters={
            "type": "object",
            "properties": {
                "file": {"type": "string", "description": "Path to the source file"},
                "language": {
                    "type": "string",
                    "description": "Language id for server selection (default python)",
                },
            },
            "required": ["file"],
        },
        fn=lambda args: _codebase_lsp_symbols(args, registry),
    )

    registry.tools["codebase_index"] = ToolSpec(
        name="codebase_index",
        description="Walk the repo, parse source files, and populate the codebase index.",
        parameters={
            "type": "object",
            "properties": {
                "root": {
                    "type": "string",
                    "description": "Repo root to scan (defaults to configured cwd_root)",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Stop after N files (0 = unlimited)",
                },
                "clean": {
                    "type": "boolean",
                    "description": "Remove stale files from the index",
                },
            },
        },
        fn=lambda args: _codebase_index(args, registry),
    )
    registry._write_tools.add("codebase_index")

    registry.tools["codebase_promote"] = ToolSpec(
        name="codebase_promote",
        description="Promote indexed module summaries/docstrings into Chitta as code memories.",
        parameters={
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Stop after N indexed files (0 = unlimited)",
                },
            },
        },
        fn=lambda args: _codebase_promote(args, registry),
        metadata={"risk_tags": ["memory"]},
    )
    registry._write_tools.add("codebase_promote")

    registry.tools["superpower_code_review"] = ToolSpec(
        name="superpower_code_review",
        description=(
            "Delegate a deep code review to Claude Code or Codex CLI with SecondBrain vault "
            "context injection. Returns expert-level review with bug detection, security "
            "analysis, and improvement suggestions. "
            "USE THIS when the user asks to 'review code', 'review with claude', or 'code review'."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File or directory to review"},
                "focus": {
                    "type": "string",
                    "description": "Review focus area (e.g. 'security', 'performance', 'correctness')",  # noqa: E501
                },
                "provider": {
                    "type": "string",
                    "enum": ["claude", "codex"],
                    "description": "Which CLI to use (default: worker policy, review defaults to Claude)",  # noqa: E501
                },
                "context_topic": {
                    "type": "string",
                    "description": "Vault topic for context injection (defaults to file path stem)",
                },
            },
            "required": ["path"],
        },
        fn=lambda args: _superpower_code_review(registry, args),
        metadata={
            "tool_timeout_s": _SUPERPOWER_TOOL_TIMEOUT_S,
            "retry_on_timeout": False,
            "fallback_tool_family": _SUPERPOWER_FALLBACK_TOOL_FAMILY,
        },
    )

    registry.tools["superpower_refactor"] = ToolSpec(
        name="superpower_refactor",
        description=(
            "Delegate a refactoring task to Codex CLI with vault context. "
            "Examples: extract function, rename symbol, add type hints, convert patterns. "
            "In 'suggest' mode returns a diff; 'auto-edit' applies changes directly. "
            "USE THIS when the user asks to 'refactor with codex' or 'refactor using codex'."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File to refactor"},
                "instruction": {"type": "string", "description": "Refactoring instruction"},
                "approval_mode": {
                    "type": "string",
                    "enum": ["suggest", "auto-edit"],
                    "description": "Codex approval mode (default: worker policy, usually suggest)",
                },
                "context_topic": {
                    "type": "string",
                    "description": "Vault topic for context injection",
                },
            },
            "required": ["path", "instruction"],
        },
        fn=lambda args: _superpower_refactor(registry, args),
        surface_contract={
            "default_kind": "mixed",
            "list_status": "mixed",
            "list_notes": {
                "plan": "Codex suggest is read-only; auto-edit is blocked in plan mode",
                "ask": "Codex suggest is read-only; auto-edit requires confirmation",
                "default": "Codex suggest is read-only; auto-edit can modify files",
            },
            "rules": [
                {
                    "when": {
                        "arg_present": ["approval_mode"],
                        "arg_not_equals": {"approval_mode": "suggest"},
                    },
                    "kind": "write",
                },
                {"when": {"arg_absent": ["approval_mode"]}, "kind": "read"},
                {"when": {"arg_equals": {"approval_mode": "suggest"}}, "kind": "read"},
            ],
        },
        metadata={
            "tool_timeout_s": _SUPERPOWER_TOOL_TIMEOUT_S,
            "retry_on_timeout": False,
            "fallback_tool_family": _SUPERPOWER_FALLBACK_TOOL_FAMILY,
        },
    )

    registry.tools["superpower_generate"] = ToolSpec(
        name="superpower_generate",
        description=(
            "Delegate code generation to Claude Code or Codex CLI with vault context. "
            "Generate new files, tests, boilerplate, or documentation from natural language. "
            "USE THIS when the user says 'code this', 'build this', 'implement this', "
            "'use claude code', 'using claude code', 'use codex', or asks you to write/generate code."  # noqa: E501
        ),
        parameters={
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "Code generation task description"},
                "output_path": {
                    "type": "string",
                    "description": "Where to write generated code (optional)",
                },
                "provider": {
                    "type": "string",
                    "enum": ["claude", "codex"],
                    "description": "Which CLI to use (default: worker policy, implementation defaults to Codex)",  # noqa: E501
                },
                "approval_mode": {
                    "type": "string",
                    "enum": ["suggest", "auto-edit"],
                    "description": "Codex approval mode (default: worker policy, usually suggest)",
                },
                "context_topic": {
                    "type": "string",
                    "description": "Vault topic for context injection",
                },
            },
            "required": ["task"],
        },
        fn=lambda args: _superpower_generate(registry, args),
        surface_contract={
            "default_kind": "mixed",
            "list_status": "mixed",
            "list_notes": {
                "plan": (
                    "Codex suggest is read-only; Claude plan is read-only; output_path writes are blocked"  # noqa: E501
                ),
                "ask": (
                    "Default Codex suggest is read-only; Claude/default write modes and output_path writes require confirmation"  # noqa: E501
                ),
                "default": (
                    "Worker policy defaults implementation to Codex suggest; explicit write modes and output_path can modify files"  # noqa: E501
                ),
            },
            "rules": [
                {"when": {"arg_present": ["output_path"]}, "kind": "write"},
                {
                    "when": {
                        "arg_equals": {"provider": "codex"},
                        "arg_present": ["approval_mode"],
                        "arg_not_equals": {"approval_mode": "suggest"},
                    },
                    "kind": "write",
                },
                {
                    "when": {"arg_equals": {"provider": "codex", "approval_mode": "suggest"}},
                    "kind": "read",
                },
                {
                    "when": {"arg_equals": {"provider": "codex"}, "arg_absent": ["approval_mode"]},
                    "kind": "read",
                },
                {
                    "when": {
                        "arg_absent": ["provider"],
                        "arg_present": ["approval_mode"],
                        "arg_not_equals": {"approval_mode": "suggest"},
                    },
                    "kind": "write",
                },
                {
                    "when": {
                        "arg_absent": ["provider"],
                        "arg_equals": {"approval_mode": "suggest"},
                    },
                    "kind": "read",
                },
                {
                    "when": {"arg_equals": {"provider": "claude"}, "permission_modes": ["plan"]},
                    "kind": "read",
                },
                {"when": {"arg_equals": {"provider": "claude"}}, "kind": "write"},
                {"when": {"arg_absent": ["provider"]}, "kind": "read"},
            ],
        },
        metadata={
            "tool_timeout_s": _SUPERPOWER_TOOL_TIMEOUT_S,
            "retry_on_timeout": False,
            "fallback_tool_family": _SUPERPOWER_FALLBACK_TOOL_FAMILY,
        },
    )


def _repo_root(registry: "AgentToolRegistry") -> Path:
    return Path(registry.settings.shell_exec.cwd_root).resolve()


def _index_for_registry(registry: "AgentToolRegistry"):
    from brain.codebase import CodebaseIndex

    return CodebaseIndex(registry.settings.paths.codebase_db_path)


def _repo_relative_path(registry: "AgentToolRegistry", path: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(_repo_root(registry)).as_posix()
    except ValueError:
        return str(resolved)


def _touch_working_set_file(
    registry: "AgentToolRegistry" | None, path: Path, *, reason: str
) -> None:
    if registry is None:
        return
    run_context = registry._current_run_context()
    if run_context is None:
        return
    run_context.working_set.touch_file(_repo_relative_path(registry, path), reason=reason)


def _touch_working_set_symbol(
    registry: "AgentToolRegistry" | None, qualified_name: str, *, reason: str = "inspect"
) -> None:
    if registry is None:
        return
    run_context = registry._current_run_context()
    if run_context is None:
        return
    run_context.working_set.touch_symbol(qualified_name, reason=reason)


def _read_file(
    arguments: dict[str, Any], registry: "AgentToolRegistry" | None = None
) -> dict[str, Any]:
    path = Path(str(arguments.get("path", "")).strip())
    if not path.exists():
        return {"error": f"File not found: {path}"}
    if not path.is_file():
        return {"error": f"Not a file: {path}"}
    try:
        content = path.read_text(encoding="utf-8")
    except Exception as exc:
        return {"error": f"Read error: {exc}"}
    _touch_working_set_file(registry, path, reason="read")

    start = arguments.get("start_line")
    end = arguments.get("end_line")

    # If neither bound was supplied, advance the per-run view cursor for this
    # path so repeat reads page through the file naturally.
    run_context = registry._current_run_context() if registry is not None else None
    cursor_key = str(path)
    if start is None and end is None:
        cursor = get_view_cursor(run_context, cursor_key)
        if cursor is not None:
            start = cursor

    view = window_file(content, start_line=start, end_line=end)

    # Update the cursor only when this was a default-windowed read (no explicit
    # end_line). An explicit range is treated as a deliberate jump that should
    # not perturb the natural paging cursor.
    if end is None:
        set_view_cursor(run_context, cursor_key, view.get("next_cursor"))

    result: dict[str, Any] = {
        "path": str(path),
        "content": view["content"],
        "view_start": view["view_start"],
        "view_end": view["view_end"],
        "total_lines": view["total_lines"],
        "truncated": view["truncated"],
        # Backward-compat: legacy callers expect ``line_count`` to equal the
        # number of lines actually returned.
        "line_count": max(0, view["view_end"] - view["view_start"] + 1)
        if view["total_lines"]
        else 0,
    }
    if view["truncated"]:
        result["next_cursor"] = view["next_cursor"]
        result["hint"] = view["hint"]
    return result


def _list_directory(arguments: dict[str, Any]) -> dict[str, Any]:
    from brain.code.analyzer import list_directory

    path = Path(str(arguments.get("path", "")).strip())
    glob_pattern = arguments.get("glob")
    if not path.exists():
        return {"error": f"Path not found: {path}"}
    entries = list_directory(path, glob_pattern=glob_pattern)
    capped = cap_entries(entries, max_n=DEFAULT_LIST_CAP, label="entries")
    out: dict[str, Any] = {
        "path": str(path),
        "entries": capped["items"],
        "total": capped["total"],
        "truncated": capped["truncated"],
    }
    if capped["truncated"]:
        out["hint"] = capped["hint"]
    return out


def _post_edit_syntax_check(path: Path) -> dict[str, Any] | None:
    """Run a fast syntax check appropriate for *path*'s file type.

    Returns ``None`` when the file is fine or when no checker applies; returns a
    structured error dict (``{error, line, offset?, hint, file_type}``) when the
    on-disk content fails to parse. Pure read; never writes.

    Currently checks Python via :mod:`ast`. Other languages are intentionally
    no-op until we layer a heavier linter in (kept dependency-free for now).
    """
    suffix = path.suffix.lower()
    if suffix != ".py":
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except Exception as exc:
        return {
            "error": f"Could not re-read {path} for syntax check: {exc}",
            "file_type": "python",
        }
    try:
        ast.parse(text, filename=str(path))
    except SyntaxError as exc:
        return {
            "error": f"SyntaxError: {exc.msg}",
            "line": exc.lineno or 0,
            "offset": exc.offset or 0,
            "file_type": "python",
            "hint": (
                "Edit was reverted. Re-issue the edit with corrected syntax. "
                "Pass bypass_syntax_check=true if this is an intentional partial edit."
            ),
        }
    return None


def _write_file(
    arguments: dict[str, Any], registry: "AgentToolRegistry" | None = None
) -> dict[str, Any]:
    path = Path(str(arguments.get("path", "")).strip())
    content = str(arguments.get("content", ""))
    mode = str(arguments.get("mode", "overwrite"))
    bypass_check = bool(arguments.get("bypass_syntax_check", False))
    existed_before = path.exists()

    if mode == "create" and path.exists():
        return {"error": f"File already exists: {path}"}

    # Snapshot the prior contents so we can revert on a syntax-check failure.
    original_bytes: bytes | None = None
    if existed_before and not bypass_check:
        try:
            original_bytes = path.read_bytes()
        except Exception:
            original_bytes = None

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if mode == "append":
            with open(path, "a", encoding="utf-8") as f:
                f.write(content)
        else:
            path.write_text(content, encoding="utf-8")
    except Exception as exc:
        return {"error": f"Write error: {exc}"}

    if not bypass_check:
        check = _post_edit_syntax_check(path)
        if check is not None:
            # Revert: restore the prior bytes if we had them, otherwise unlink
            # the freshly created file so we don't leave broken artefacts.
            if original_bytes is not None:
                try:
                    path.write_bytes(original_bytes)
                except Exception:
                    pass
            elif not existed_before:
                try:
                    path.unlink()
                except Exception:
                    pass
            return {
                "ok": False,
                "path": str(path),
                "reverted": True,
                **check,
            }

    _touch_working_set_file(
        registry,
        path,
        reason="create" if mode == "create" or not existed_before else "edit",
    )

    return {
        "ok": True,
        "path": str(path),
        "mode": mode,
        "bytes_written": len(content.encode("utf-8")),
    }


def _edit_file(
    arguments: dict[str, Any], registry: "AgentToolRegistry" | None = None
) -> dict[str, Any]:
    path = Path(str(arguments.get("path", "")).strip())
    if not path.exists():
        return {"error": f"File not found: {path}"}
    if not path.is_file():
        return {"error": f"Not a file: {path}"}

    new_string = str(arguments.get("new_string", ""))
    old_string = arguments.get("old_string", "")
    replace_all = bool(arguments.get("replace_all", False))
    insert_line = arguments.get("insert_line")
    bypass_check = bool(arguments.get("bypass_syntax_check", False))

    try:
        content = path.read_text(encoding="utf-8")
    except Exception as exc:
        return {"error": f"Read error: {exc}"}
    original_text = content

    def _apply_and_check(new_text: str, mode: str, extra: dict[str, Any]) -> dict[str, Any]:
        try:
            path.write_text(new_text, encoding="utf-8")
        except Exception as exc:
            return {"error": f"Write error: {exc}"}
        if not bypass_check:
            check = _post_edit_syntax_check(path)
            if check is not None:
                # Revert; never leave a broken file on disk for a known-bad edit.
                try:
                    path.write_text(original_text, encoding="utf-8")
                except Exception:
                    pass
                return {
                    "ok": False,
                    "path": str(path),
                    "mode": mode,
                    "reverted": True,
                    **check,
                }
        _touch_working_set_file(registry, path, reason="edit")
        return {"ok": True, "path": str(path), "mode": mode, **extra}

    # Insert mode: old_string is empty/absent and insert_line is set
    if (not old_string) and insert_line is not None:
        lines = content.splitlines(keepends=True)
        idx = max(0, int(insert_line) - 1)
        # Ensure new_string ends with newline for clean insertion
        insert_text = new_string if new_string.endswith("\n") else new_string + "\n"
        lines.insert(idx, insert_text)
        return _apply_and_check("".join(lines), "insert", {"line": int(insert_line)})

    if not old_string:
        return {
            "error": "old_string is required for replace mode (or set insert_line for insert mode)"
        }

    count = content.count(old_string)
    if count == 0:
        return {"error": f"old_string not found in {path}"}
    if count > 1 and not replace_all:
        return {
            "error": f"old_string matches {count} locations in {path}. "
            "Provide more context to make it unique, or set replace_all=true."
        }

    if replace_all:
        new_content = content.replace(old_string, new_string)
    else:
        new_content = content.replace(old_string, new_string, 1)

    return _apply_and_check(new_content, "replace", {"replacements": count if replace_all else 1})


def _analyze_code(
    arguments: dict[str, Any], registry: "AgentToolRegistry" | None = None
) -> dict[str, Any]:
    from brain.code.analyzer import analyze_file

    path = Path(str(arguments.get("path", "")).strip())
    if not path.exists():
        return {"error": f"File not found: {path}"}
    if not path.is_file():
        return {"error": f"Not a file: {path}"}
    _touch_working_set_file(registry, path, reason="inspect")
    result = analyze_file(path)
    return result.to_dict()


# ---------------------------------------------------------------------------
# SOTA tools: grep, find_references, find_definition, analyze_dependencies
# ---------------------------------------------------------------------------


def _grep_codebase(
    arguments: dict[str, Any], registry: "AgentToolRegistry" | None = None
) -> dict[str, Any]:
    """Regex search across files with context."""
    pattern = str(arguments.get("pattern", "")).strip()
    if not pattern:
        return {"error": "pattern is required"}

    root = Path(arguments["path"]) if arguments.get("path") else Path.cwd()
    if not root.exists():
        return {"error": f"Path not found: {root}"}

    glob_filter = arguments.get("glob")
    ctx = int(arguments.get("context_lines", 2))
    max_results = min(int(arguments.get("max_results", _MAX_GREP_RESULTS)), 200)
    case_insensitive = bool(arguments.get("case_insensitive", False))

    flags = re.IGNORECASE if case_insensitive else 0
    try:
        regex = re.compile(pattern, flags)
    except re.error as exc:
        return {"error": f"Invalid regex: {exc}"}

    if glob_filter:
        files = sorted(root.rglob(glob_filter))
    else:
        files = sorted(
            p
            for p in root.rglob("*")
            if p.is_file() and not any(part.startswith(".") for part in p.parts)
        )

    matches: list[dict[str, Any]] = []
    files_with_matches: set[str] = set()

    for fp in files:
        if len(matches) >= max_results:
            break
        if not fp.is_file():
            continue
        try:
            lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:
            continue

        for i, line in enumerate(lines):
            if regex.search(line):
                start = max(0, i - ctx)
                end = min(len(lines), i + ctx + 1)
                matches.append(
                    {
                        "file": str(fp.relative_to(root)) if fp.is_relative_to(root) else str(fp),
                        "line": i + 1,
                        "content": line.rstrip(),
                        "context_before": [
                            context_line.rstrip() for context_line in lines[start:i]
                        ],
                        "context_after": [
                            context_line.rstrip() for context_line in lines[i + 1 : end]
                        ],
                    }
                )
                files_with_matches.add(str(fp))
                _touch_working_set_file(registry, fp, reason="match")
                if len(matches) >= max_results:
                    break

    return {
        "pattern": pattern,
        "matches": matches,
        "total_matches": len(matches),
        "files_with_matches": len(files_with_matches),
        "truncated": len(matches) >= max_results,
    }


def _find_references(
    arguments: dict[str, Any], registry: "AgentToolRegistry" | None = None
) -> dict[str, Any]:
    """Find all references to a symbol across the project using AST + regex."""
    symbol = str(arguments.get("symbol", "")).strip()
    if not symbol:
        return {"error": "symbol is required"}
    _touch_working_set_symbol(registry, symbol, reason="inspect")

    root = Path(arguments["path"]) if arguments.get("path") else Path.cwd()
    if not root.exists():
        return {"error": f"Path not found: {root}"}

    references: list[dict[str, Any]] = []
    definition: dict[str, Any] | None = None

    py_files = sorted(root.rglob("*.py"))
    for fp in py_files:
        if any(part.startswith(".") for part in fp.parts):
            continue
        try:
            source = fp.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(fp))
        except Exception:
            continue

        rel = str(fp.relative_to(root)) if fp.is_relative_to(root) else str(fp)

        for node in ast.walk(tree):
            # Definition sites
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == symbol:
                definition = {"file": rel, "line": node.lineno, "kind": "function"}
                references.append({"file": rel, "line": node.lineno, "kind": "definition"})
            elif isinstance(node, ast.ClassDef) and node.name == symbol:
                definition = {"file": rel, "line": node.lineno, "kind": "class"}
                references.append({"file": rel, "line": node.lineno, "kind": "definition"})
            # Import sites
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name == symbol or alias.asname == symbol:
                        references.append({"file": rel, "line": node.lineno, "kind": "import"})
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == symbol or alias.asname == symbol:
                        references.append({"file": rel, "line": node.lineno, "kind": "import"})
            # Call sites
            elif isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name) and func.id == symbol:
                    references.append({"file": rel, "line": node.lineno, "kind": "call"})
                elif isinstance(func, ast.Attribute) and func.attr == symbol:
                    references.append({"file": rel, "line": node.lineno, "kind": "call"})
            # Name references (variable access)
            elif isinstance(node, ast.Name) and node.id == symbol:
                # Deduplicate with already-found calls/definitions
                lineno = node.lineno
                if not any(r["file"] == rel and r["line"] == lineno for r in references):
                    references.append({"file": rel, "line": lineno, "kind": "reference"})
        if any(ref["file"] == rel for ref in references):
            _touch_working_set_file(registry, fp, reason="match")

    return {
        "symbol": symbol,
        "definition": definition,
        "references": references,
        "count": len(references),
    }


def _find_definition(
    arguments: dict[str, Any], registry: "AgentToolRegistry" | None = None
) -> dict[str, Any]:
    """Jump to the definition of a symbol."""
    symbol = str(arguments.get("symbol", "")).strip()
    if not symbol:
        return {"error": "symbol is required"}
    _touch_working_set_symbol(registry, symbol, reason="inspect")

    root = Path(arguments["path"]) if arguments.get("path") else Path.cwd()
    if not root.exists():
        return {"error": f"Path not found: {root}"}

    py_files = sorted(root.rglob("*.py"))
    definitions: list[dict[str, Any]] = []

    for fp in py_files:
        if any(part.startswith(".") for part in fp.parts):
            continue
        try:
            source = fp.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(fp))
        except Exception:
            continue

        rel = str(fp.relative_to(root)) if fp.is_relative_to(root) else str(fp)

        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == symbol:
                args = [a.arg for a in node.args.args]
                definitions.append(
                    {
                        "file": rel,
                        "line": node.lineno,
                        "end_line": getattr(node, "end_lineno", None),
                        "kind": "function",
                        "signature": f"{symbol}({', '.join(args)})",
                        "docstring": ast.get_docstring(node),
                    }
                )
                _touch_working_set_file(registry, fp, reason="inspect")
            elif isinstance(node, ast.ClassDef) and node.name == symbol:
                bases = [ast.unparse(b) for b in node.bases]
                definitions.append(
                    {
                        "file": rel,
                        "line": node.lineno,
                        "end_line": getattr(node, "end_lineno", None),
                        "kind": "class",
                        "signature": f"class {symbol}({', '.join(bases)})"
                        if bases
                        else f"class {symbol}",
                        "docstring": ast.get_docstring(node),
                    }
                )
                _touch_working_set_file(registry, fp, reason="inspect")
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == symbol:
                        definitions.append(
                            {
                                "file": rel,
                                "line": node.lineno,
                                "end_line": getattr(node, "end_lineno", None),
                                "kind": "variable",
                                "signature": symbol,
                                "docstring": None,
                            }
                        )
                        _touch_working_set_file(registry, fp, reason="inspect")
            # Check nested definitions inside classes
            elif isinstance(node, ast.ClassDef):
                for item in node.body:
                    if (
                        isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and item.name == symbol
                    ):
                        args = [a.arg for a in item.args.args]
                        definitions.append(
                            {
                                "file": rel,
                                "line": item.lineno,
                                "end_line": getattr(item, "end_lineno", None),
                                "kind": "method",
                                "signature": f"{node.name}.{symbol}({', '.join(args)})",
                                "docstring": ast.get_docstring(item),
                            }
                        )
                        _touch_working_set_file(registry, fp, reason="inspect")

    if not definitions:
        return {"symbol": symbol, "found": False, "definitions": []}
    return {"symbol": symbol, "found": True, "definitions": definitions}


def _analyze_dependencies(
    arguments: dict[str, Any], registry: "AgentToolRegistry" | None = None
) -> dict[str, Any]:
    """Analyze import graph, detect circular deps and unused imports."""
    root = Path(arguments["path"]) if arguments.get("path") else Path.cwd()
    if not root.exists():
        return {"error": f"Path not found: {root}"}

    # Build import graph
    internal_modules: set[str] = set()
    external_deps: set[str] = set()
    # module_name -> set of imported module_names
    graph: dict[str, set[str]] = {}
    unused_imports: list[dict[str, Any]] = []

    py_files = sorted(root.rglob("*.py"))
    for fp in py_files:
        if any(part.startswith(".") for part in fp.parts):
            continue
        try:
            source = fp.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(fp))
        except Exception:
            continue
        _touch_working_set_file(registry, fp, reason="inspect")

        rel = str(fp.relative_to(root)) if fp.is_relative_to(root) else str(fp)
        # Derive a module name from path
        module_parts = fp.relative_to(root).with_suffix("").parts
        module_name = ".".join(module_parts)
        internal_modules.add(module_name)
        graph.setdefault(module_name, set())

        # Collect all names used in the module (rough heuristic)
        all_names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                all_names.add(node.id)
            elif isinstance(node, ast.Attribute):
                all_names.add(node.attr)

        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    dep = alias.name.split(".")[0]
                    name_used = alias.asname or alias.name.split(".")[-1]
                    graph[module_name].add(alias.name)
                    if name_used not in all_names:
                        unused_imports.append(
                            {"file": rel, "import": alias.name, "line": node.lineno}
                        )
            elif isinstance(node, ast.ImportFrom):
                dep_module = node.module or ""
                dep = dep_module.split(".")[0]
                graph[module_name].add(dep_module)
                for alias in node.names:
                    name_used = alias.asname or alias.name
                    if name_used not in all_names and alias.name != "*":
                        unused_imports.append(
                            {
                                "file": rel,
                                "import": f"from {dep_module} import {alias.name}",
                                "line": node.lineno,
                            }
                        )

    # Classify internal vs external
    top_level_pkg = root.name
    for mod_deps in graph.values():
        for dep in mod_deps:
            dep_top = dep.split(".")[0]
            if dep_top in internal_modules or dep.startswith(top_level_pkg):
                pass  # internal
            else:
                external_deps.add(dep_top)

    # Detect circular dependencies via DFS
    circular: list[list[str]] = []
    visited: set[str] = set()
    rec_stack: list[str] = []

    def _dfs(node: str) -> None:
        if len(circular) >= 10:
            return
        visited.add(node)
        rec_stack.append(node)
        for neighbor in graph.get(node, set()):
            # Only check internal edges
            if neighbor not in internal_modules:
                continue
            if neighbor in rec_stack:
                cycle_start = rec_stack.index(neighbor)
                circular.append(rec_stack[cycle_start:] + [neighbor])
            elif neighbor not in visited:
                _dfs(neighbor)
        rec_stack.pop()

    for mod in sorted(internal_modules):
        if mod not in visited:
            _dfs(mod)

    return {
        "modules": len(internal_modules),
        "external_dependencies": sorted(external_deps),
        "external_count": len(external_deps),
        "circular_dependencies": circular[:10],
        "circular_count": len(circular),
        "unused_imports": unused_imports[:50],
        "unused_count": len(unused_imports),
    }


def _codebase_status(arguments: dict[str, Any], registry: "AgentToolRegistry") -> dict[str, Any]:
    _ = arguments
    with _index_for_registry(registry) as index:
        stats = index.stats()
    return {
        "file_count": stats.file_count,
        "symbol_count": stats.symbol_count,
        "last_indexed_at": stats.last_indexed_at,
        "by_kind": stats.by_kind,
    }


def _codebase_search(arguments: dict[str, Any], registry: "AgentToolRegistry") -> dict[str, Any]:
    query = str(arguments.get("query", "")).strip()
    if not query:
        return {"error": "query is required"}
    kind = str(arguments.get("kind", "")).strip() or None
    limit = min(max(int(arguments.get("limit", 25)), 1), 100)
    with _index_for_registry(registry) as index:
        hits = index.search_symbols(query, kind=kind, limit=limit)
    results = []
    for hit in hits:
        _touch_working_set_symbol(registry, hit.symbol.qualified_name, reason="inspect")
        _touch_working_set_file(registry, _repo_root(registry) / hit.file_path, reason="inspect")
        results.append(
            {
                "name": hit.symbol.name,
                "qualified_name": hit.symbol.qualified_name,
                "kind": hit.symbol.kind.value,
                "file_path": hit.file_path,
                "line_start": hit.symbol.line_start,
                "line_end": hit.symbol.line_end,
                "signature": hit.symbol.signature,
                "is_public": hit.symbol.is_public,
            }
        )
    return {"query": query, "kind": kind, "results": results, "count": len(results)}


def _codebase_context(arguments: dict[str, Any], registry: "AgentToolRegistry") -> dict[str, Any]:
    from brain.codebase import build_context_document

    with _index_for_registry(registry) as index:
        doc = build_context_document(
            index,
            repo_root=_repo_root(registry),
            focus=str(arguments.get("focus", "")).strip() or None,
            max_packages=int(arguments.get("max_packages", 12)),
            samples_per_package=int(arguments.get("samples_per_package", 5)),
            max_top_modules=int(arguments.get("max_top_modules", 15)),
            recent_commits=int(arguments.get("recent_commits", 10)),
        )
    payload = doc.to_dict()
    payload["markdown"] = doc.to_markdown()
    return payload


def _codebase_working_set(
    arguments: dict[str, Any], registry: "AgentToolRegistry"
) -> dict[str, Any]:
    from brain.codebase import enrich

    run_context = registry._current_run_context()
    if run_context is None:
        return {
            "working_set": {"files": [], "symbols": [], "file_count": 0, "symbol_count": 0},
            "enriched": None,
        }

    payload: dict[str, Any] = {"working_set": run_context.working_set.to_dict()}
    if bool(arguments.get("enrich", True)):
        with _index_for_registry(registry) as index:
            ctx = enrich(
                run_context.working_set,
                index,
                symbols_per_file=int(arguments.get("symbols_per_file", 6)),
            )
        payload["enriched"] = ctx.to_dict()
        if bool(arguments.get("markdown", False)):
            payload["markdown"] = ctx.to_markdown()
    else:
        payload["enriched"] = None
    return payload


def _codebase_lsp_servers(
    arguments: dict[str, Any], registry: "AgentToolRegistry"
) -> dict[str, Any]:
    from brain.codebase.lsp import available_servers

    _ = registry
    language = str(arguments.get("language", "")).strip() or None
    servers = available_servers(language=language)
    return {
        "language": language,
        "servers": [
            {"name": server.name, "language": server.language, "command": server.command}
            for server in servers
        ],
        "count": len(servers),
    }


def _codebase_lsp_symbols(
    arguments: dict[str, Any], registry: "AgentToolRegistry"
) -> dict[str, Any]:
    from brain.codebase.lsp import probe_file

    file_arg = str(arguments.get("file", "")).strip()
    if not file_arg:
        return {"error": "file is required"}
    file_path = Path(file_arg).resolve()
    language = str(arguments.get("language", "python")).strip() or "python"
    result = probe_file(file_path, language=language, repo_root=_repo_root(registry))
    if not result.ok:
        return {"error": result.error or "unknown LSP error"}
    _touch_working_set_file(registry, file_path, reason="inspect")
    for symbol in result.symbols:
        _touch_working_set_symbol(registry, symbol.qualified_name, reason="inspect")
    return {
        "server": result.server.name if result.server else None,
        "symbols": [
            {
                "name": symbol.name,
                "qualified_name": symbol.qualified_name,
                "kind": symbol.kind.value,
                "line_start": symbol.line_start,
                "line_end": symbol.line_end,
                "parent": symbol.parent_qualified,
                "signature": symbol.signature,
            }
            for symbol in result.symbols
        ],
        "count": len(result.symbols),
    }


def _codebase_index(arguments: dict[str, Any], registry: "AgentToolRegistry") -> dict[str, Any]:
    from brain.codebase import CodebaseSensor
    from brain.codebase.sensor import SensorReport

    root = (
        Path(str(arguments.get("root", "")).strip()).resolve()
        if arguments.get("root")
        else _repo_root(registry)
    )
    limit = max(int(arguments.get("limit", 0)), 0)
    clean = bool(arguments.get("clean", False))
    sensor = CodebaseSensor(root)
    report = SensorReport()
    seen: set[str] = set()
    removed = 0
    count = 0

    with _index_for_registry(registry) as index:
        for result in sensor.scan(report):
            existing_sha = index.file_sha(result.file.path)
            if existing_sha != result.file.sha256:
                index.upsert_file(result.file)
                index.replace_symbols(result.file.path, result.symbols)
            seen.add(result.file.path)
            count += 1
            if limit and count >= limit:
                break
        if clean:
            for path in index.known_paths() - seen:
                index.delete_file(path)
                removed += 1
        stats = index.stats()

    return {
        "repo_root": str(root),
        "files_scanned": report.files_scanned,
        "files_parsed": report.files_parsed,
        "files_skipped": report.files_skipped,
        "symbols_found": report.symbols_found,
        "syntax_errors": report.syntax_errors,
        "files_removed": removed,
        "index_file_count": stats.file_count,
        "index_symbol_count": stats.symbol_count,
    }


def _codebase_promote(arguments: dict[str, Any], registry: "AgentToolRegistry") -> dict[str, Any]:
    from brain.antahkarana.chitta.store import ChittaStore
    from brain.codebase.bridge import ChittaCodeBridge

    limit = max(int(arguments.get("limit", 0)), 0) or None
    chitta = ChittaStore(registry.settings.paths.antahkarana_db_path)
    with _index_for_registry(registry) as index:
        bridge = ChittaCodeBridge(index, chitta)
        report = bridge.promote_all(limit=limit)
    return {
        "files_considered": report.files_considered,
        "files_promoted": report.files_promoted,
        "files_skipped": report.files_skipped,
    }


# ---------------------------------------------------------------------------
# Superpower tools: Claude Code / Codex bridges
# ---------------------------------------------------------------------------


def _load_superpower_worker_policy():
    from brain.superpowers.worker_policy import SuperpowerWorkerPolicy, load_worker_policy

    try:
        return load_worker_policy()
    except Exception:
        return SuperpowerWorkerPolicy()


def _get_bridge_and_context(
    registry: "AgentToolRegistry",
    provider: str,
    context_topic: str | None,
    *,
    context_limit: int | None = None,
) -> tuple[Any, str]:
    """Get the appropriate bridge instance and vault context preamble."""
    if provider == "codex":
        from brain.superpowers.codex_bridge import CodexBridge

        bridge = CodexBridge()
    else:
        from brain.superpowers.claude_bridge import ClaudeBridge

        bridge = ClaudeBridge()

    if not bridge.available():
        raise RuntimeError(f"{provider} CLI binary not found on PATH. Install it first.")

    preamble = ""
    if context_topic:
        try:
            results = registry.retriever.search(str(context_topic), top_k=8)
            parts = [f"[{r.source_path}] {r.content[:800]}" for r in results]
            preamble = "\n\n".join(parts)[: context_limit or _MAX_CONTEXT_CHARS]
        except Exception:
            pass  # Graceful degradation

    return bridge, preamble


def _default_superpower_provider(task: str, *, purpose: str | None = None) -> str:
    policy = _load_superpower_worker_policy()
    selected = policy.route_task(task, purpose=purpose)
    return "claude" if selected not in {"claude", "codex"} else selected


def _default_codex_approval_mode() -> str:
    return _load_superpower_worker_policy().safety.codex_default_approval_mode


def _superpower_workspace_kwargs(registry: "AgentToolRegistry") -> dict[str, Any]:
    cwd = registry.settings.shell_exec.cwd_root
    add_dirs: list[Path] = []
    for candidate in (cwd, registry.settings.paths.vault):
        path = Path(candidate).expanduser().resolve()
        if path.exists() and path not in add_dirs:
            add_dirs.append(path)
    return {"cwd": cwd, "add_dirs": add_dirs}


def _claude_permission_mode(registry: "AgentToolRegistry") -> str:
    mode = registry.permission_mode
    mapping = {
        PermissionMode.ASK: "default",
        PermissionMode.PLAN: "plan",
        PermissionMode.AUTO_EDIT: "acceptEdits",
        PermissionMode.BYPASS: "bypassPermissions",
        PermissionMode.AUTO: "auto",
    }
    return mapping.get(mode, "default")


def _superpower_failure(
    *,
    provider: str,
    error: str,
    approval_mode: str | None = None,
    reason: str,
) -> dict[str, Any]:
    response: dict[str, Any] = {
        "provider": provider,
        "ok": False,
        "status": "error",
        "error": error,
        "failure_reason": reason,
        "retryable": False,
        "fallback_recommended": True,
        "fallback_tool_family": _SUPERPOWER_FALLBACK_TOOL_FAMILY,
    }
    if approval_mode is not None:
        response["approval_mode"] = approval_mode
    return response


def _superpower_response(
    *,
    provider: str,
    result: Any,
    approval_mode: str | None = None,
    output_key: str = "output",
) -> dict[str, Any]:
    if result.ok:
        response: dict[str, Any] = {
            "provider": provider,
            "ok": True,
            output_key: result.stdout,
            "context_chars": result.context_chars,
        }
        runtime_metadata = getattr(result, "runtime_metadata", None)
        if isinstance(runtime_metadata, dict):
            response["bridge_runtime_metadata"] = runtime_metadata
        structured_output = getattr(result, "structured_output", None)
        if isinstance(structured_output, dict):
            response["bridge_contract"] = f"{provider}_v1"
            response["bridge_result"] = structured_output
            for key in (
                "status",
                "summary",
                "write_status",
                "changed_files",
                "notes",
                "next_action",
            ):
                if key in structured_output:
                    response[key] = structured_output[key]
        events = getattr(result, "events", None)
        if isinstance(events, list) and events:
            response["bridge_events"] = events
            response["bridge_event_count"] = len(events)
            response["bridge_event_types"] = [
                str(event.get("type") or event.get("event") or "unknown")
                for event in events
                if isinstance(event, dict)
            ]
        if approval_mode is not None:
            response["approval_mode"] = approval_mode
        return response

    error_text = (result.stderr or "").strip() or (result.stdout or "").strip()
    if not error_text:
        error_text = f"{provider} bridge exited with code {result.returncode} without output"
    runtime_metadata = getattr(result, "runtime_metadata", None)
    assistant_error = ""
    api_error_status = ""
    if isinstance(runtime_metadata, dict):
        assistant_error = str(runtime_metadata.get("assistant_error") or "").strip().lower()
        api_error_status = str(runtime_metadata.get("api_error_status") or "").strip()
    lowered = error_text.lower()
    if "timed out" in lowered:
        reason = "bridge_timeout"
    elif (
        assistant_error == "rate_limit" or api_error_status == "429" or "hit your limit" in lowered
    ):
        reason = "bridge_rate_limited"
    elif (
        assistant_error == "authentication_failed"
        or "not logged in" in lowered
        or "/login" in lowered
    ):
        reason = "bridge_auth_required"
    else:
        reason = "bridge_failed"
    response = _superpower_failure(
        provider=provider,
        error=error_text,
        approval_mode=approval_mode,
        reason=reason,
    )
    response["context_chars"] = result.context_chars
    if isinstance(runtime_metadata, dict):
        response["bridge_runtime_metadata"] = runtime_metadata
    structured_output = getattr(result, "structured_output", None)
    if isinstance(structured_output, dict):
        response["bridge_contract"] = f"{provider}_v1"
        response["bridge_result"] = structured_output
        for key in ("status", "summary", "write_status", "changed_files", "notes", "next_action"):
            if key in structured_output:
                response[key] = structured_output[key]
    events = getattr(result, "events", None)
    if isinstance(events, list) and events:
        response["bridge_events"] = events
        response["bridge_event_count"] = len(events)
        response["bridge_event_types"] = [
            str(event.get("type") or event.get("event") or "unknown")
            for event in events
            if isinstance(event, dict)
        ]
    response[output_key] = None
    return response


def _superpower_code_review(
    registry: "AgentToolRegistry", arguments: dict[str, Any]
) -> dict[str, Any]:
    """Delegate code review to Claude Code or Codex with vault context."""
    path_str = str(arguments.get("path", "")).strip()
    if not path_str:
        return {"error": "path is required"}
    path = Path(path_str)
    if not path.exists():
        return {"error": f"Path not found: {path}"}

    provider = str(
        arguments.get("provider") or _default_superpower_provider(path_str, purpose="review")
    )
    focus = arguments.get("focus")
    context_topic = arguments.get("context_topic") or path.stem

    try:
        bridge, preamble = _get_bridge_and_context(
            registry,
            provider,
            context_topic,
            context_limit=_load_superpower_worker_policy().context.max_context_chars,
        )
    except RuntimeError as exc:
        return _superpower_failure(
            provider=provider,
            error=str(exc),
            reason="bridge_unavailable",
        )

    # Build review task with optional focus
    task_parts = [f"Review the code at {path}"]
    if focus:
        task_parts.append(f"with a focus on {focus}")
    task_parts.append(
        "Identify bugs, security issues, performance problems, and suggest improvements."
    )

    result = bridge.review(
        str(path),
        context_preamble=preamble,
        **_superpower_workspace_kwargs(registry),
    )
    return _superpower_response(
        provider=provider,
        result=result,
        output_key="review",
    )


def _superpower_refactor(
    registry: "AgentToolRegistry", arguments: dict[str, Any]
) -> dict[str, Any]:
    """Delegate refactoring to Codex CLI with vault context."""
    path_str = str(arguments.get("path", "")).strip()
    if not path_str:
        return {"error": "path is required"}
    path = Path(path_str)
    if not path.exists():
        return {"error": f"Path not found: {path}"}

    instruction = str(arguments.get("instruction", "")).strip()
    if not instruction:
        return {"error": "instruction is required"}

    approval_mode = str(arguments.get("approval_mode") or _default_codex_approval_mode())
    context_topic = arguments.get("context_topic") or path.stem

    try:
        bridge, preamble = _get_bridge_and_context(
            registry,
            "codex",
            context_topic,
            context_limit=_load_superpower_worker_policy().context.max_context_chars,
        )
    except RuntimeError as exc:
        return _superpower_failure(
            provider="codex",
            error=str(exc),
            approval_mode=approval_mode,
            reason="bridge_unavailable",
        )

    task = f"Refactor {path}: {instruction}"
    result = bridge.run(
        task,
        context_preamble=preamble,
        approval_mode=approval_mode,
        **_superpower_workspace_kwargs(registry),
    )
    return _superpower_response(
        provider="codex",
        result=result,
        approval_mode=approval_mode,
    )


def _superpower_generate(
    registry: "AgentToolRegistry", arguments: dict[str, Any]
) -> dict[str, Any]:
    """Delegate code generation to Claude Code or Codex with vault context."""
    task = str(arguments.get("task", "")).strip()
    if not task:
        return {"error": "task is required"}

    provider = str(
        arguments.get("provider") or _default_superpower_provider(task, purpose="implementation")
    )
    output_path = arguments.get("output_path")
    approval_mode = str(arguments.get("approval_mode") or _default_codex_approval_mode())
    context_topic = arguments.get("context_topic") or task[:80]

    try:
        bridge, preamble = _get_bridge_and_context(
            registry,
            provider,
            context_topic,
            context_limit=_load_superpower_worker_policy().context.max_context_chars,
        )
    except RuntimeError as exc:
        return _superpower_failure(
            provider=provider,
            error=str(exc),
            approval_mode=approval_mode if provider == "codex" else None,
            reason="bridge_unavailable",
        )

    if provider == "codex":
        result = bridge.run(
            task,
            context_preamble=preamble,
            approval_mode=approval_mode,
            **_superpower_workspace_kwargs(registry),
        )
    else:
        result = bridge.run(
            task,
            context_preamble=preamble,
            permission_mode=_claude_permission_mode(registry),
            **_superpower_workspace_kwargs(registry),
        )

    response = _superpower_response(
        provider=provider,
        result=result,
        approval_mode=approval_mode if provider == "codex" else None,
    )

    # Optionally write output to file (for Claude provider which returns text)
    if output_path and result.ok and result.stdout:
        out = Path(output_path)
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(result.stdout, encoding="utf-8")
            response["written_to"] = str(out)
        except Exception as exc:
            response["write_error"] = str(exc)

    return response
