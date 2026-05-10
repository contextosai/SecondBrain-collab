"""The /mcp slash command with list and call subcommands."""

from __future__ import annotations

import json
from typing import Any

from rich.json import JSON
from rich.table import Table

from .base import CommandContext


class MCPCommand:
    name = "mcp"
    aliases: tuple[str, ...] = ()
    help_text = "/mcp <list|call> ..."

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "list": {
                "--server": None,
                "--tools": None,
            },
            "call": {"--args-json": None},
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        from brain.mcp import build_mcp_host

        if len(tokens) < 2:
            ctx.console.print("[red]Usage:[/red] /mcp <list|call> ...")
            return False
        subcommand = tokens[1].lower()

        host = build_mcp_host(ctx.settings)

        if subcommand == "call":
            self._call(tokens, ctx, host)
        elif subcommand == "list":
            self._list(tokens, ctx, host)
        else:
            ctx.console.print("[red]Usage:[/red] /mcp <list|call> ...")
        return False

    def _call(self, tokens: list[str], ctx: CommandContext, host: Any) -> None:
        if len(tokens) < 4:
            ctx.console.print("[red]Usage:[/red] /mcp call <server> <tool> [--args-json <json>]")
            return
        server = tokens[2]
        tool = tokens[3]
        args_json = "{}"
        args = tokens[4:]
        i = 0
        while i < len(args):
            flag = args[i]
            if flag == "--args-json":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --args-json[/red]")
                    return
                args_json = args[i + 1]
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag for /mcp call:[/red] {flag}")
            return

        try:
            arguments = json.loads(args_json)
            if not isinstance(arguments, dict):
                raise ValueError("args_json must be a JSON object")
        except (json.JSONDecodeError, ValueError) as exc:
            ctx.console.print(f"[red]Invalid --args-json:[/red] {exc}")
            return
        try:
            result = host.call_tool(server=server, tool_name=tool, arguments=arguments)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return
        if result.ok:
            ctx.console.print("[green]MCP call succeeded.[/green]")
            ctx.console.print(JSON.from_data(result.output))
            return
        ctx.console.print(f"[red]MCP call failed:[/red] {result.error_code} {result.error_message}")

    def _list(self, tokens: list[str], ctx: CommandContext, host: Any) -> None:
        server: str | None = None
        include_tools = False
        args = tokens[2:]
        i = 0
        while i < len(args):
            flag = args[i]
            if flag == "--tools":
                include_tools = True
                i += 1
                continue
            if flag == "--server":
                if i + 1 >= len(args):
                    ctx.console.print("[red]Missing value for --server[/red]")
                    return
                server = args[i + 1]
                i += 2
                continue
            ctx.console.print("[red]Usage:[/red] /mcp list [--server <name>] [--tools]")
            return

        statuses = host.list_servers()
        if server:
            statuses = [s for s in statuses if s.server == server]
            if not statuses:
                ctx.console.print(f"[red]Unknown MCP server:[/red] {server}")
                return

        if not statuses:
            ctx.console.print(
                "[dim]No MCP servers configured. Add control_plane.mcp_servers in config.[/dim]"
            )
            return

        table = Table(title=f"MCP Servers (host protocol {host.protocol_version})")
        table.add_column("Server", style="cyan")
        table.add_column("Enabled", style="green")
        table.add_column("Transport", style="magenta")
        table.add_column("Protocol", style="white")
        table.add_column("Compatible", style="yellow")
        table.add_column("Reason", style="dim")
        for s in statuses:
            table.add_row(
                s.server,
                "yes" if s.enabled else "no",
                s.transport,
                s.protocol_version,
                "yes" if s.compatible else "no",
                s.reason,
            )
        ctx.console.print(table)

        if include_tools:
            try:
                tool_map = host.list_tools(server=server)
            except Exception as exc:
                ctx.console.print(f"[yellow]Unable to list MCP tools:[/yellow] {exc}")
                return
            for srv, tool_list in tool_map.items():
                t = Table(title=f"MCP Tools: {srv}")
                t.add_column("Tool", style="cyan")
                t.add_column("Description", style="white")
                for tool_meta in tool_list:
                    t.add_row(tool_meta.name, tool_meta.description or "")
                if not tool_list:
                    t.add_row("-", "[dim]No tools or incompatible server[/dim]")
                ctx.console.print(t)
