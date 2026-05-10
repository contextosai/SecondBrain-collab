"""Base abstractions for chat slash commands."""

from __future__ import annotations

import json
import shlex
from dataclasses import dataclass
from typing import Any, Callable, Protocol, runtime_checkable

from rich.console import Console

from brain.interactive_prompt import prompt_confirm
from brain.policies import PermissionMode


@dataclass
class CommandContext:
    """Shared dependencies injected into every slash command."""

    console: Console
    event_log: Any  # brain.state.EventLog
    settings: Any  # brain.config.Settings
    tools: Any  # brain.agent.tools.AgentToolRegistry
    harness: Any  # brain.agent.harness.AgentHarness
    session_store: Any  # brain.chat.session_store.SessionStore
    compactor: Any  # brain.context.compaction.ContextCompactor
    auto_compact: bool
    repl: Any | None = None  # brain.chat.repl.ChatRepl — set after REPL init
    transport: Any | None = None  # brain.chat.transport.ChatTransport — set after REPL init
    health_monitor: Any | None = None  # brain.chat.health_policy.ChatHealthMonitor
    request_command_approval: Callable[[str], dict[str, Any] | None] | None = None
    approved_command_request: dict[str, Any] | None = None

    def print_json(self, payload: Any) -> None:
        """Render JSON payloads safely without Rich markup interpretation."""
        serialized = json.dumps(payload, indent=2, ensure_ascii=False, default=str)
        self.console.print(serialized, markup=False)


@runtime_checkable
class SlashCommand(Protocol):
    """Protocol that every slash command must implement."""

    name: str
    aliases: tuple[str, ...]
    help_text: str

    @property
    def completions(self) -> dict[str, Any] | None:
        """Return nested-completer dict for this command, or None."""
        ...

    def handle(
        self,
        tokens: list[str],
        state: Any,  # ChatSessionState
        ctx: CommandContext,
    ) -> bool:
        """Handle the command. Return True to exit the REPL."""
        ...


def tokenize_slash(text: str, console: Console) -> list[str] | None:
    """Shell-split a slash command line, printing errors on failure."""
    try:
        return shlex.split(text)
    except ValueError as exc:
        console.print(f"[red]Invalid command syntax:[/red] {exc}")
        return None


def confirm_mutating_command(
    state: Any,
    ctx: CommandContext,
    *,
    command_name: str,
    force_yes: bool = False,
) -> bool:
    """Gate mutating commands behind permission mode checks."""
    if state.permission_mode == PermissionMode.PLAN:
        ctx.console.print(
            f"[yellow]Plan mode blocks mutating commands like {command_name}.[/yellow]"
        )
        return False
    if state.permission_mode in {PermissionMode.AUTO_EDIT, PermissionMode.BYPASS}:
        return True
    if force_yes:
        return True
    approved_request = getattr(ctx, "approved_command_request", None)
    if isinstance(approved_request, dict):
        approved_payload = approved_request.get("payload", {}) or {}
        approved_name = str(
            approved_payload.get("command_name") or approved_request.get("tool_name") or ""
        ).strip()
        if approved_name and approved_name == command_name:
            return True
    request_command_approval = getattr(ctx, "request_command_approval", None)
    if callable(request_command_approval):
        approval = request_command_approval(command_name)
        if approval is not None:
            ctx.console.print(
                "[yellow]Approval required. Approve in the web UI to resume this command.[/yellow]"
            )
            return False
    if prompt_confirm(
        console=ctx.console,
        prompt=f"Allow mutating command {command_name} for this operation?",
        default=False,
        history_name="chat_confirm",
    ):
        return True
    ctx.console.print("[dim]Command cancelled.[/dim]")
    return False
