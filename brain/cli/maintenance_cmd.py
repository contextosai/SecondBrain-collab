"""``sb maintenance`` — manual hook into the background maintenance loop."""

from __future__ import annotations

import json

import typer

from brain.cli._factory import console
from brain.config import get_state_dir
from brain.runtime.maintenance import (
    DEFAULT_ARCHIVE_TTL_HOURS,
    DEFAULT_INTERVAL_SECONDS,
    MaintenanceRuntime,
)


def register(app: typer.Typer) -> None:
    @app.command("tick")
    def maintenance_tick(
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
        archive_ttl_hours: float = typer.Option(
            DEFAULT_ARCHIVE_TTL_HOURS,
            "--archive-ttl-hours",
            min=0.0,
            help="Drop bridge-archive envelopes older than N hours.",
        ),
    ) -> None:
        """Run a single maintenance tick synchronously (no background loop)."""
        runtime = MaintenanceRuntime(
            get_state_dir(),
            archive_ttl_hours=archive_ttl_hours,
            disabled=False,
        )
        report = runtime.run_once()
        payload = report.to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if report.paused:
            console.print("[yellow]paused (sentinel active)[/yellow]")
        console.print(f"[bold]tick[/bold]: {report.tick_number}")
        console.print(f"[bold]duration_ms[/bold]: {report.duration_ms:.2f}")
        console.print(
            f"[bold]friction[/bold]: {report.findings_high} high · "
            f"{report.findings_warning} warning · {report.findings_total} total"
        )
        console.print(f"[bold]archive_purged[/bold]: {report.archive_purged}")
        if report.stale_daemons:
            console.print(f"[bold]stale_daemons[/bold]: {', '.join(report.stale_daemons)}")
        if report.errors:
            from rich.table import Table

            table = Table(show_header=True, header_style="bold red")
            table.add_column("step")
            table.add_column("error", overflow="fold")
            for step, msg in report.errors.items():
                table.add_row(step, msg)
            console.print(table)

    @app.command("config")
    def maintenance_config() -> None:
        """Show the effective maintenance configuration."""
        runtime = MaintenanceRuntime(get_state_dir(), disabled=False)
        console.print(
            f"[bold]interval_seconds[/bold]: {runtime.interval_seconds}  "
            f"(default {DEFAULT_INTERVAL_SECONDS})"
        )
        console.print(
            f"[bold]archive_ttl_hours[/bold]: {runtime.archive_ttl_hours}  "
            f"(default {DEFAULT_ARCHIVE_TTL_HOURS})"
        )
        console.print(f"[bold]disabled[/bold]: {runtime.disabled}")
