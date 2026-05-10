"""Provider capability slash commands for the chat REPL."""

from __future__ import annotations

from typing import Any

from brain.chat.provider_capabilities import (
    capability_table,
    provider_capability_rows,
    provider_detail_panel,
)

from .base import CommandContext


class ProvidersCommand:
    name = "providers"
    aliases: tuple[str, ...] = ()
    help_text = "/providers [filter|--json]"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        rows = provider_capability_rows(chat_only=True)
        return {str(row.get("name") or row.get("provider")): None for row in rows}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        args = [token for token in tokens[1:] if token.strip()]
        json_out = "--json" in args
        filters = [token.lower() for token in args if token != "--json"]
        rows = provider_capability_rows(chat_only=True)
        if filters:
            query = " ".join(filters)
            rows = [
                row
                for row in rows
                if query
                in " ".join(
                    [
                        str(row.get("name") or row.get("provider") or ""),
                        str(row.get("family") or ""),
                        str(row.get("default_model") or ""),
                    ]
                ).lower()
            ]
        if json_out:
            ctx.print_json({"providers": rows})
            return False
        if not rows:
            ctx.console.print("[dim]No providers match this filter.[/dim]")
            return False
        if len(rows) == 1:
            ctx.console.print(provider_detail_panel(rows[0]))
            return False
        ctx.console.print(capability_table(rows))
        ctx.console.print(
            "[dim]Use /provider for current provider detail or /models <provider> for models.[/dim]"
        )
        return False
