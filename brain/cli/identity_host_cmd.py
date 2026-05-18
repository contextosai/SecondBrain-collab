"""``sb host`` — per-machine identity CLI."""

from __future__ import annotations

import json

import typer

from brain.cli._factory import console
from brain.config import get_state_dir
from brain.runtime.identity import (
    ensure_identity,
    read_identity,
    rename_identity,
)


def register(app: typer.Typer) -> None:
    @app.command("show")
    def host_show(
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
    ) -> None:
        """Show this machine's identity (creates one on first call)."""
        identity = ensure_identity(get_state_dir())
        if json_out:
            typer.echo(json.dumps(identity.to_dict(), indent=2))
            return
        console.print(f"[bold]machine_id[/bold]: {identity.machine_id}")
        console.print(f"[bold]label[/bold]:      {identity.label}")
        console.print(f"[bold]hostname[/bold]:   {identity.hostname}")
        console.print(f"[bold]created_at[/bold]: {identity.created_at}")

    @app.command("rename")
    def host_rename(
        label: str = typer.Argument(..., help="New human-readable label."),
    ) -> None:
        """Set the human-readable label for this machine."""
        identity = rename_identity(get_state_dir(), label)
        console.print(f"[green]label set:[/green] {identity.label}")

    @app.command("get")
    def host_get(
        field: str = typer.Argument(
            "machine_id", help="Field to print: machine_id | label | hostname | created_at."
        ),
    ) -> None:
        """Print a single identity field (handy for shell pipelines)."""
        identity = read_identity(get_state_dir())
        if identity is None:
            identity = ensure_identity(get_state_dir())
        data = identity.to_dict()
        if field not in data:
            console.print(f"[red]unknown field:[/red] {field}")
            raise typer.Exit(2)
        typer.echo(str(data[field]))
