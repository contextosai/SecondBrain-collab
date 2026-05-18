"""``sb sentinel`` — workspace pause / suppress signals CLI."""

from __future__ import annotations

import json
from typing import Optional

import typer

from brain.cli._factory import console
from brain.config import get_state_dir
from brain.runtime.sentinels import (
    KNOWN_SENTINELS,
    clear_sentinel,
    list_sentinels,
    read_sentinel,
    set_sentinel,
)


def register(app: typer.Typer) -> None:
    @app.command("set")
    def sentinel_set(
        name: str = typer.Argument(..., help="Sentinel name (e.g. pause, dnd, presenter)."),
        reason: str = typer.Option("", "--reason", help="Why this sentinel was set."),
        duration: Optional[str] = typer.Option(
            None,
            "--duration",
            help="TTL: <N>s, <N>m, <N>h, <N>d. Defaults to no expiry.",
        ),
        until: Optional[str] = typer.Option(
            None, "--until", help="ISO timestamp at which this sentinel expires."
        ),
    ) -> None:
        """Set or refresh a sentinel."""
        duration_s = _parse_duration(duration) if duration else None
        s = set_sentinel(
            get_state_dir(),
            name,
            reason=reason,
            duration_seconds=duration_s,
            until=until,
        )
        suffix = f" (until {s.until})" if s.until else ""
        console.print(f"[green]set[/green] {s.name}{suffix}")

    @app.command("clear")
    def sentinel_clear(
        name: str = typer.Argument(..., help="Sentinel name."),
    ) -> None:
        """Clear a sentinel."""
        removed = clear_sentinel(get_state_dir(), name)
        if removed:
            console.print(f"[green]cleared[/green] {name}")
        else:
            console.print(f"[dim]no sentinel named[/dim] {name}")

    @app.command("list")
    def sentinel_list(
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
    ) -> None:
        """List live (non-expired) sentinels."""
        sentinels = list_sentinels(get_state_dir())
        if json_out:
            typer.echo(json.dumps([s.to_dict() for s in sentinels], indent=2))
            return
        if not sentinels:
            console.print("[dim]No active sentinels.[/dim]")
            return
        from rich.table import Table

        table = Table(show_header=True, header_style="bold")
        table.add_column("name")
        table.add_column("until")
        table.add_column("set_by")
        table.add_column("reason", overflow="fold")
        for s in sentinels:
            table.add_row(s.name, s.until or "—", s.set_by or "—", s.reason or "—")
        console.print(table)

    @app.command("show")
    def sentinel_show(
        name: str = typer.Argument(..., help="Sentinel name."),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
    ) -> None:
        """Show a single sentinel."""
        s = read_sentinel(get_state_dir(), name)
        if s is None:
            if json_out:
                typer.echo("null")
                return
            console.print(f"[dim]no sentinel named[/dim] {name}")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(s.to_dict(), indent=2))
            return
        console.print(f"[bold]name[/bold]: {s.name}")
        console.print(f"[bold]reason[/bold]: {s.reason or '—'}")
        console.print(f"[bold]until[/bold]: {s.until or '—'}")
        console.print(f"[bold]set_by[/bold]: {s.set_by or '—'}")
        console.print(f"[bold]set_at[/bold]: {s.set_at}")

    @app.command("known")
    def sentinel_known() -> None:
        """List the names recognized by built-in consumers."""
        for name in KNOWN_SENTINELS:
            console.print(f"  {name}")


_DURATION_UNITS = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


def _parse_duration(spec: str) -> float:
    """Parse ``5m``, ``2h``, ``3d`` into seconds. Raises on bad input."""
    spec = spec.strip().lower()
    if not spec:
        raise typer.BadParameter("empty duration")
    unit = spec[-1]
    if unit.isdigit():
        unit = "s"
        number = spec
    else:
        number = spec[:-1]
    if unit not in _DURATION_UNITS:
        raise typer.BadParameter(f"unknown duration unit: {unit!r}")
    try:
        magnitude = float(number)
    except ValueError as exc:
        raise typer.BadParameter(f"bad duration: {spec!r}") from exc
    if magnitude < 0:
        raise typer.BadParameter("duration must be non-negative")
    return magnitude * _DURATION_UNITS[unit]
