"""CLI commands for Claude Code Routine templates (sb routines templates ...)."""

from __future__ import annotations

import json

import typer
from rich.console import Console
from rich.table import Table

console = Console()


def register(routines_app: typer.Typer) -> None:
    templates_app = typer.Typer(help="Claude Code Routine templates for SecondBrain.")
    routines_app.add_typer(templates_app, name="templates")

    @templates_app.command("list")
    def templates_list(
        trigger: str = typer.Option(
            "", "--trigger", "-t", help="Filter by trigger type: schedule | api | github"
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """List all available Routine templates."""
        from brain.routines import registry

        templates = registry.by_trigger(trigger) if trigger else registry.all()

        if json_out:
            typer.echo(json.dumps([t.to_summary() for t in templates], indent=2))
            return

        table = Table(title="Claude Code Routine Templates", show_lines=True)
        table.add_column("Name", style="cyan", no_wrap=True)
        table.add_column("Trigger", style="yellow")
        table.add_column("Schedule / Event", style="dim")
        table.add_column("Description")

        for t in templates:
            timing = ""
            if t.schedule:
                timing = t.schedule.description or t.schedule.cron
            elif t.github:
                timing = f"{t.github.event}.{t.github.action}"
            table.add_row(t.name, t.trigger_type.value, timing, t.description)

        console.print(table)
        console.print(
            "\n[dim]Use [bold]sb routines templates show <name>[/bold] "
            "to see the full prompt and /schedule command.[/dim]"
        )

    @templates_app.command("show")
    def templates_show(
        name: str = typer.Argument(..., help="Template name (e.g. daily-ingest-sweep)"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Show a template's full prompt and how to deploy it via /schedule."""
        from brain.routines import registry

        try:
            tpl = registry.get(name)
        except KeyError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        if json_out:
            out = tpl.to_summary()
            out["prompt"] = tpl.prompt
            out["schedule_command"] = tpl.schedule_command()
            typer.echo(json.dumps(out, indent=2))
            return

        console.print(f"\n[bold cyan]{tpl.name}[/bold cyan]  [{tpl.trigger_type.value}]")
        console.print(f"[dim]{tpl.description}[/dim]\n")

        if tpl.tags:
            console.print(f"[dim]Tags: {', '.join(tpl.tags)}[/dim]")
        console.print(f"[dim]Model: {tpl.model}[/dim]")
        console.print(f"[dim]MCP: {', '.join(tpl.mcp_servers)}[/dim]\n")

        console.print("[bold]Deploy with:[/bold]")
        console.print(f"  [green]{tpl.schedule_command()}[/green]\n")

        console.print("[bold]Prompt:[/bold]")
        console.print(tpl.prompt)

    @templates_app.command("init")
    def templates_init(
        name: str = typer.Argument(..., help="Template name to scaffold locally"),
        output: str = typer.Option("", "--output", "-o", help="Output file path (default: stdout)"),
    ) -> None:
        """Output a template's prompt ready to paste into the /schedule wizard."""
        from brain.routines import registry

        try:
            tpl = registry.get(name)
        except KeyError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        content = f"# Routine: {tpl.name}\n# Trigger: {tpl.trigger_type.value}"
        if tpl.schedule:
            content += f" ({tpl.schedule.description or tpl.schedule.cron})"
        elif tpl.github:
            content += f" ({tpl.github.event}.{tpl.github.action})"
        content += f"\n# Model: {tpl.model}\n\n{tpl.prompt}\n"

        if output:
            from pathlib import Path

            Path(output).write_text(content)
            console.print(f"[green]Written to {output}[/green]")
        else:
            typer.echo(content)
