"""``sb activity`` — owner-activity tracker CLI."""

from __future__ import annotations

import json
from typing import Optional

import typer

from brain.cli._factory import console
from brain.config import get_state_dir
from brain.runtime.owner_activity import (
    list_channels,
    read_channel,
    read_last,
    record_activity,
    seconds_since_last,
)


def register(app: typer.Typer) -> None:
    @app.command("touch")
    def activity_touch(
        channel: str = typer.Option(
            "cli", "--channel", help="Channel label (cli, chat, voice, discord, …)."
        ),
        summary: str = typer.Option("", "--summary", help="Short note about this activity."),
        user_id: str = typer.Option("", "--user-id", help="User identifier."),
        metadata: Optional[str] = typer.Option(
            None, "--metadata", help="JSON object of extra metadata."
        ),
    ) -> None:
        """Record an owner-activity event for ``channel``."""
        meta: dict = {}
        if metadata:
            try:
                meta = json.loads(metadata)
                if not isinstance(meta, dict):
                    raise ValueError("metadata must be a JSON object")
            except ValueError as exc:
                console.print(f"[red]Invalid --metadata JSON:[/red] {exc}")
                raise typer.Exit(2)
        record = record_activity(
            get_state_dir(),
            channel,
            summary=summary,
            user_id=user_id,
            metadata=meta,
        )
        console.print(f"[green]recorded[/green] {record.channel} @ {record.ts}")

    @app.command("show")
    def activity_show(
        channel: Optional[str] = typer.Argument(
            None, help="Channel to inspect (default: latest across all channels)."
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
    ) -> None:
        """Show the most-recent activity (overall or for one channel)."""
        record = read_channel(get_state_dir(), channel) if channel else read_last(get_state_dir())
        if record is None:
            if json_out:
                typer.echo("null")
                return
            console.print("[dim]No activity recorded.[/dim]")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(record.to_dict(), indent=2))
            return
        age = seconds_since_last(
            get_state_dir(),
            channel,
        )
        console.print(f"[bold]channel[/bold]: {record.channel}")
        console.print(f"[bold]ts[/bold]:      {record.ts}")
        if age is not None:
            console.print(f"[bold]age[/bold]:     {age:.1f}s")
        if record.summary:
            console.print(f"[bold]summary[/bold]: {record.summary}")
        if record.user_id:
            console.print(f"[bold]user_id[/bold]: {record.user_id}")

    @app.command("recent")
    def activity_recent(
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
    ) -> None:
        """List one record per channel, newest first."""
        records = list_channels(get_state_dir())
        if json_out:
            typer.echo(json.dumps([r.to_dict() for r in records], indent=2))
            return
        if not records:
            console.print("[dim]No activity recorded.[/dim]")
            return
        from rich.table import Table

        table = Table(show_header=True, header_style="bold")
        table.add_column("channel")
        table.add_column("ts")
        table.add_column("summary", overflow="fold")
        for r in records:
            table.add_row(r.channel, r.ts, r.summary or "—")
        console.print(table)
