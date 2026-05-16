"""Unified capability bundle and inventory commands."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer
from rich.json import JSON
from rich.table import Table

from brain.capabilities import (
    CapabilityBundle,
    build_capability_inventory,
    validate_capability_bundle_file,
)
from brain.cli._factory import _ensure_initialized, console, get_settings


def register(capabilities_app: typer.Typer) -> None:
    @capabilities_app.command("list")
    def capabilities_list(
        kind: Optional[str] = typer.Option(None, "--kind", help="Filter by capability kind."),
        tag: Optional[str] = typer.Option(None, "--tag", help="Filter by tag/category."),
        include_disabled: bool = typer.Option(
            False,
            "--all",
            help="Include disabled workflows and non-active agents.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """List workflows, agents, plugins, and plugin capabilities in one inventory."""
        settings = get_settings() if _state_free_kind(kind) else _ensure_initialized()
        inventory = build_capability_inventory(
            settings=settings,
            include_disabled=include_disabled,
            kinds=[kind] if kind else None,
        ).filter(kind=kind, tag=tag)
        payload = inventory.to_dict()

        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return

        if not inventory.items:
            console.print("[dim]No capabilities found.[/dim]")
            return

        table = Table(title=f"Capabilities ({inventory.count})")
        table.add_column("Kind", style="magenta")
        table.add_column("ID", style="cyan")
        table.add_column("Title", style="white")
        table.add_column("Source", style="dim")
        table.add_column("Tags", style="green")
        for item in inventory.items:
            table.add_row(
                item.kind,
                item.id,
                item.title,
                item.source,
                ", ".join(item.tags[:4]),
            )
        console.print(table)

    @capabilities_app.command("show")
    def capabilities_show(
        capability_id: str = typer.Argument(..., help="Capability id."),
        kind: Optional[str] = typer.Option(None, "--kind", help="Restrict lookup by kind."),
        include_disabled: bool = typer.Option(
            False,
            "--all",
            help="Include disabled workflows and non-active agents.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Show one inventory capability by id."""
        settings = get_settings() if _state_free_kind(kind) else _ensure_initialized()
        item = build_capability_inventory(
            settings=settings,
            include_disabled=include_disabled,
            kinds=[kind] if kind else None,
        ).find(capability_id, kind=kind)
        if item is None:
            console.print(f"[red]Unknown capability:[/red] {capability_id}")
            raise typer.Exit(1)

        payload = item.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        console.print(JSON(json.dumps(payload, indent=2, ensure_ascii=True)))

    @capabilities_app.command("validate")
    def capabilities_validate(
        path: Path = typer.Argument(..., help="Capability bundle YAML/JSON file."),
        check_paths: bool = typer.Option(
            False,
            "--check-paths",
            help="Resolve local file references and require them to exist.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Validate a capability bundle without installing or running anything."""
        settings = _ensure_initialized() if check_paths else None
        result = validate_capability_bundle_file(path, check_paths=check_paths, settings=settings)
        payload = result.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
        elif result.valid:
            assert result.bundle is not None
            console.print(
                f"[green]ok[/green] {result.bundle.id} "
                f"({result.bundle.total_contributions} contribution(s))"
            )
        else:
            console.print("[red]Capability bundle validation failed.[/red]")
            for error in result.errors:
                console.print(f"- {error}")
        if not result.valid:
            raise typer.Exit(1)

    @capabilities_app.command("schema")
    def capabilities_schema(
        json_out: bool = typer.Option(True, "--json/--no-json", help="Output JSON schema."),
    ) -> None:
        """Print the canonical CapabilityBundle JSON schema."""
        payload = CapabilityBundle.model_json_schema()
        text = json.dumps(payload, indent=2, ensure_ascii=True, sort_keys=True)
        if json_out:
            typer.echo(text)
            return
        console.print(JSON(text))


def _state_free_kind(kind: str | None) -> bool:
    if not kind:
        return False
    normalized = kind.strip().casefold()
    return normalized == "plugin" or normalized.startswith("plugin_")
