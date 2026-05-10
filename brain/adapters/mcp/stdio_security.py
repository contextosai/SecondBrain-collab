"""Validation helpers for launching stdio MCP servers."""

from __future__ import annotations

import re
import shlex
from collections.abc import Sequence

DEFAULT_FORBIDDEN_STDIO_COMMANDS: tuple[str, ...] = (
    "sh",
    "bash",
    "zsh",
    "fish",
    "dash",
    "ksh",
    "cmd",
    "cmd.exe",
    "powershell",
    "powershell.exe",
    "pwsh",
    "pwsh.exe",
    "osascript",
)

_SHELL_META_RE = re.compile(r"[|&;<>\n\r`$]")


def validate_stdio_command(
    *,
    server_name: str,
    command: str | None,
    allowed_commands: Sequence[str] = (),
    forbidden_commands: Sequence[str] = DEFAULT_FORBIDDEN_STDIO_COMMANDS,
    require_allowlist: bool = False,
) -> None:
    """Reject shell-shaped stdio MCP commands before a process is spawned."""
    if not command:
        raise ValueError(f"MCP stdio server '{server_name}' is missing a command")

    if command != command.strip():
        raise ValueError(
            f"MCP stdio server '{server_name}' command must not contain surrounding whitespace"
        )

    if _SHELL_META_RE.search(command):
        raise ValueError(
            f"MCP stdio server '{server_name}' command contains shell metacharacters; "
            "configure a single executable command and put arguments in args"
        )

    try:
        parts = shlex.split(command)
    except ValueError as exc:
        raise ValueError(
            f"MCP stdio server '{server_name}' command is not a valid executable token"
        ) from exc
    if parts != [command]:
        raise ValueError(
            f"MCP stdio server '{server_name}' command must be a single executable; "
            "move command arguments into args"
        )

    executable = _command_basename(command).lower()
    forbidden = {item.lower() for item in forbidden_commands}
    if executable in forbidden:
        raise ValueError(
            f"MCP stdio server '{server_name}' uses blocked shell command '{executable}'"
        )

    allowed = tuple(item.strip() for item in allowed_commands if item and item.strip())
    if require_allowlist and not allowed:
        raise ValueError(
            f"MCP stdio server '{server_name}' requires a reviewed stdio command allowlist"
        )
    if allowed and not _matches_allowlist(command, allowed):
        raise ValueError(
            f"MCP stdio server '{server_name}' command '{command}' is not in "
            "control_plane.mcp_stdio_allowed_commands"
        )


def _command_basename(command: str) -> str:
    normalized = command.rstrip("/\\")
    return re.split(r"[/\\]", normalized)[-1] if normalized else command


def _matches_allowlist(command: str, allowed_commands: Sequence[str]) -> bool:
    basename = _command_basename(command)
    for allowed in allowed_commands:
        if "/" in allowed or "\\" in allowed:
            if command == allowed:
                return True
            continue
        if command == allowed or basename == allowed:
            return True
    return False
