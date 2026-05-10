"""CLI: sb parity — capability parity audit."""

from __future__ import annotations

import json

import typer
from rich.table import Table

from brain.cli._factory import console

parity_app = typer.Typer(help="Parity audit — check capability coverage.")


def register(app: typer.Typer) -> None:
    app.add_typer(parity_app, name="parity")


@parity_app.command("audit")
def parity_audit(
    json_out: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Show capability coverage table."""
    from brain.parity.audit import run_parity_audit

    report = run_parity_audit()

    if json_out:
        console.print_json(json.dumps(report.to_dict()))
        return

    # Summary panel
    pct = report.coverage_ratio * 100
    console.print(
        f"\n[bold]Capability Parity Report[/bold]  "
        f"[green]{report.implemented}[/green]/{report.total} implemented "
        f"([{'green' if pct >= 80 else 'yellow' if pct >= 50 else 'red'}]{pct:.1f}%[/])\n"
    )

    # Per-category breakdown
    table = Table(title="Coverage by Category", show_lines=False)
    table.add_column("Category", style="bold")
    table.add_column("Implemented", justify="right", style="green")
    table.add_column("Planned", justify="right", style="yellow")
    table.add_column("Stub", justify="right", style="dim")
    table.add_column("Total", justify="right")

    for cat, counts in sorted(report.by_category.items()):
        impl = counts.get("implemented", 0)
        plan = counts.get("planned", 0)
        stub = counts.get("stub", 0)
        total = sum(counts.values())
        table.add_row(cat, str(impl), str(plan), str(stub), str(total))

    console.print(table)

    if report.missing:
        console.print(
            f"\n[yellow]{len(report.missing)} non-implemented:[/yellow] "
            + ", ".join(report.missing[:10])
        )
        if len(report.missing) > 10:
            console.print(f"  … and {len(report.missing) - 10} more")


@parity_app.command("list")
def parity_list(
    status: str = typer.Option(
        "", "--status", help="Filter by status (implemented/planned/stub/deprecated)"
    ),
    category: str = typer.Option("", "--category", help="Filter by category"),
    json_out: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """List capability entries with optional filters."""
    from brain.parity.catalog import load_catalog, CapabilityStatus

    catalog = load_catalog()
    entries = catalog.entries

    if status:
        try:
            st = CapabilityStatus(status.lower())
            entries = [e for e in entries if e.status == st]
        except ValueError:
            console.print(f"[red]Unknown status: {status}[/red]")
            raise typer.Exit(code=1)

    if category:
        entries = [e for e in entries if e.category == category]

    if json_out:
        console.print_json(json.dumps([e.to_dict() for e in entries]))
        return

    table = Table(show_lines=False)
    table.add_column("Name", style="bold")
    table.add_column("Category")
    table.add_column("Status")
    table.add_column("Description")

    status_colors = {
        "implemented": "green",
        "planned": "yellow",
        "stub": "dim",
        "deprecated": "red",
    }

    for entry in entries:
        color = status_colors.get(entry.status.value, "white")
        table.add_row(
            entry.name,
            entry.category,
            f"[{color}]{entry.status.value}[/{color}]",
            entry.description[:60] + ("…" if len(entry.description) > 60 else ""),
        )

    console.print(table)
    console.print(f"\n{len(entries)} entries")
