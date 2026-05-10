"""Pre-built ClaudeAgentOptions configurations for common SecondBrain workflows."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from claude_agent_sdk.types import ClaudeAgentOptions

REPO_ROOT = Path(__file__).resolve().parents[2]
_PYTHON = str(REPO_ROOT / ".venv" / "bin" / "python")


# MCP server config read from .claude/settings.json at import time.
def _sb_mcp_config() -> dict[str, Any]:
    import json

    settings_path = REPO_ROOT / ".claude" / "settings.json"
    try:
        data = json.loads(settings_path.read_text())
        return data["mcpServers"]["secondbrain"]
    except Exception:
        return {
            "command": _PYTHON,
            "args": ["-m", "brain.mcp.cc_server"],
            "env": {"PYTHONPATH": str(REPO_ROOT)},
        }


def _augment(
    tools: list[str],
    *,
    interactive: bool,
    with_subagents: bool,
) -> list[str]:
    out = list(tools)
    if interactive and "AskUserQuestion" not in out:
        out.append("AskUserQuestion")
    if with_subagents and "Agent" not in out:
        out.append("Agent")
    return out


def readonly_config(
    model: str | None = None,
    *,
    interactive: bool = False,
    with_subagents: bool = False,
) -> ClaudeAgentOptions:
    """Read-only vault research — no writes, no shell commands.

    Tools: Read, Glob, Grep, WebSearch, WebFetch + secondbrain MCP.
    """
    return ClaudeAgentOptions(
        allowed_tools=_augment(
            ["Read", "Glob", "Grep", "WebSearch", "WebFetch"],
            interactive=interactive,
            with_subagents=with_subagents,
        ),
        mcp_servers={"secondbrain": _sb_mcp_config()},
        permission_mode="default",
        model=model,
        cwd=str(REPO_ROOT),
    )


def research_config(
    model: str | None = None,
    *,
    interactive: bool = False,
    with_subagents: bool = False,
) -> ClaudeAgentOptions:
    """Full research mode — vault search, web, and light bash for sb commands.

    Tools: Read, Glob, Grep, Bash (sb * only), WebSearch, WebFetch + secondbrain MCP.
    """
    return ClaudeAgentOptions(
        allowed_tools=_augment(
            ["Read", "Glob", "Grep", "WebSearch", "WebFetch", "Bash"],
            interactive=interactive,
            with_subagents=with_subagents,
        ),
        mcp_servers={"secondbrain": _sb_mcp_config()},
        permission_mode="acceptEdits",
        model=model,
        cwd=str(REPO_ROOT),
    )


def coding_config(
    model: str | None = None,
    *,
    interactive: bool = False,
    with_subagents: bool = False,
) -> ClaudeAgentOptions:
    """Full coding mode — all built-in tools + secondbrain MCP.

    Suitable for code generation, refactoring, and writing tests.
    """
    return ClaudeAgentOptions(
        allowed_tools=_augment(
            ["Read", "Write", "Edit", "Bash", "Glob", "Grep", "WebSearch", "WebFetch"],
            interactive=interactive,
            with_subagents=with_subagents,
        ),
        mcp_servers={"secondbrain": _sb_mcp_config()},
        permission_mode="acceptEdits",
        model=model,
        cwd=str(REPO_ROOT),
    )
