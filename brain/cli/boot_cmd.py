"""CLI: sb boot — bootstrap graph inspection."""

from __future__ import annotations

import json

import typer
from rich.table import Table

from brain.cli._factory import console

boot_app = typer.Typer(help="Bootstrap graph — run and inspect startup stages.")


def register(app: typer.Typer) -> None:
    app.add_typer(boot_app, name="boot")


@boot_app.command("run")
def boot_run(
    skip_slow: bool = typer.Option(False, "--skip-slow", help="Skip provider/MCP/plugin checks"),
    json_out: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Run bootstrap graph and show stage results."""
    from brain.boot.graph import run_boot_graph

    report = run_boot_graph(skip_slow=skip_slow)

    if json_out:
        console.print_json(json.dumps(report.to_dict()))
        if not report.all_ok:
            raise typer.Exit(code=1)
        return

    table = Table(title="Bootstrap Graph", show_lines=False)
    table.add_column("Stage", style="bold")
    table.add_column("Status", justify="center")
    table.add_column("Detail")
    table.add_column("ms", justify="right", style="dim")

    for stage in report.stages:
        if stage.skipped:
            status = "[dim]SKIP[/dim]"
        elif stage.ok:
            status = "[green]OK[/green]"
        else:
            status = "[red]FAIL[/red]"
        table.add_row(
            stage.name.value,
            status,
            stage.detail,
            f"{stage.duration_ms:.1f}",
        )

    console.print(table)

    overall = (
        "[green]all stages passed[/green]" if report.all_ok else "[red]some stages failed[/red]"
    )
    console.print(f"Total: {report.total_ms:.1f} ms — {overall}")

    if not report.all_ok:
        raise typer.Exit(code=1)
