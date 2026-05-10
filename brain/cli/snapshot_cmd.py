"""``sb snapshot`` — export a standard brain-state snapshot to JSON."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console

console = Console()


def register(app: typer.Typer) -> None:
    """Register the ``sb snapshot`` command."""

    @app.command("snapshot")
    def snapshot_cmd(
        preset: str = typer.Option(
            "default",
            "--preset",
            help="Snapshot preset: default | full | light",
        ),
        as_of: Optional[str] = typer.Option(
            None,
            "--as-of",
            help="ISO datetime for point-in-time snapshot (default: now).",
        ),
        include: Optional[str] = typer.Option(
            None,
            "--include",
            help="Comma-separated source names (overrides --preset).",
        ),
        out: Optional[Path] = typer.Option(
            None,
            "--out",
            help="Write JSON output to this file path (default: stdout).",
        ),
        schema_version: str = typer.Option(
            "v1",
            "--schema-version",
            help="Target schema version.",
        ),
        validate_only: bool = typer.Option(
            False,
            "--validate-only/--no-validate-only",
            help="Parse and validate the snapshot without printing it.",
        ),
        no_cache: bool = typer.Option(
            False,
            "--no-cache/--cache",
            help="Force a fresh retrieval (skip cache).",
        ),
    ) -> None:
        """Export a standard brain-state snapshot to JSON.

        Examples:

            sb snapshot
            sb snapshot --preset full --out snap.json
            sb snapshot --include memory,events --validate-only
        """
        from brain.sdk import SecondBrain
        from brain.sdk.errors import SBError

        try:
            sb = SecondBrain.local()
        except SBError as exc:
            console.print(f"[red]Error:[/red] {exc}")
            raise typer.Exit(code=1)

        resolved_include: list[str] | str = preset
        if include:
            resolved_include = [s.strip() for s in include.split(",") if s.strip()]

        try:
            snap = sb.snapshot(
                as_of=as_of,
                include=resolved_include,
                schema_version=schema_version,
                cache=not no_cache,
            )
        except SBError as exc:
            console.print(f"[red]Snapshot error:[/red] {exc}")
            raise typer.Exit(code=1)

        if validate_only:
            errors = sb.schema.validate(snap)
            if errors:
                console.print("[red]Validation failed:[/red]")
                for e in errors:
                    console.print(f"  • {e}")
                raise typer.Exit(code=1)
            console.print(
                f"[green]✓[/green] Snapshot v{snap.meta.schema_version} is valid "
                f"(snapshot_id: {snap.meta.snapshot_id[:16]}…)"
            )
            return

        json_output = snap.to_json()

        if out:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json_output)
            console.print(f"[green]✓[/green] Snapshot written to [bold]{out}[/bold]")
        else:
            sys.stdout.write(json_output)
            sys.stdout.write("\n")
