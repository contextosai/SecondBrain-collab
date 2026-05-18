"""``sb friction`` — accumulate-friction detector CLI."""

from __future__ import annotations

import json
from typing import Optional

import typer

from brain.cli._factory import console
from brain.friction import Severity, available_probes, scan


def register(app: typer.Typer) -> None:
    @app.command("scan")
    def friction_scan(
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
        min_severity: str = typer.Option(
            "info", "--min", help="Minimum severity (info | warning | high)."
        ),
        only: Optional[str] = typer.Option(
            None, "--only", help="Comma-separated probe names to run."
        ),
    ) -> None:
        """Scan for accumulating friction (stale tasks, old loops, gaps)."""
        try:
            min_sev = Severity(min_severity.strip().lower())
        except ValueError:
            console.print(
                f"[red]Invalid --min:[/red] {min_severity!r} (expected info/warning/high)"
            )
            raise typer.Exit(2)
        names: Optional[list[str]] = None
        if only:
            names = [s.strip() for s in only.split(",") if s.strip()]
        report = scan(only=names).filter(min_sev)
        if json_out:
            typer.echo(json.dumps(report.to_dict(), indent=2))
            return
        if not report.findings:
            console.print("[green]No friction detected.[/green]")
            return
        from rich.table import Table

        table = Table(show_header=True, header_style="bold")
        table.add_column("severity")
        table.add_column("probe")
        table.add_column("summary")
        table.add_column("action", overflow="fold")
        for f in report.findings:
            color = {
                Severity.HIGH: "red",
                Severity.WARNING: "yellow",
                Severity.INFO: "dim",
            }[f.severity]
            table.add_row(
                f"[{color}]{f.severity.value}[/{color}]",
                f.probe,
                f.summary,
                f.suggested_action or "—",
            )
        console.print(table)
        console.print(
            f"\n[bold]{report.high_count}[/bold] high · "
            f"[bold]{report.warning_count}[/bold] warning · "
            f"[bold]{report.count}[/bold] total finding(s)"
        )

    @app.command("probes")
    def friction_probes() -> None:
        """List available friction probes."""
        for name in available_probes():
            console.print(f"  {name}")
