"""CLI command for exporting the schema used by desktop/UI parity layers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer

from brain.ui_schema import CLI_SCHEMA_PATH, generate_cli_schema, load_cli_schema, write_cli_schema

from ._factory import console


def register(app: typer.Typer) -> None:
    @app.command("ui-schema")
    def ui_schema_cmd(
        output: Optional[Path] = typer.Option(
            None,
            "--output",
            "-o",
            help="Write schema JSON to this path. Defaults to stdout.",
        ),
        write_default: bool = typer.Option(
            False,
            "--write-default",
            help="Write schema to canonical path (brain/ui_schema/cli_schema.json).",
        ),
        check: bool = typer.Option(
            False,
            "--check",
            help="Exit non-zero when generated schema differs from canonical file.",
        ),
    ) -> None:
        """Generate and print/export the CLI schema for UI command parity."""
        schema = generate_cli_schema()

        if check:
            if not CLI_SCHEMA_PATH.exists():
                console.print(f"[red]Schema file missing:[/red] {CLI_SCHEMA_PATH}")
                raise typer.Exit(1)
            current = load_cli_schema(CLI_SCHEMA_PATH)
            if current != schema:
                console.print(
                    "[red]CLI schema drift detected.[/red] Regenerate with: sb ui-schema --write-default"  # noqa: E501
                )
                raise typer.Exit(1)
            if output is None and not write_default:
                return

        if write_default:
            destination = write_cli_schema(CLI_SCHEMA_PATH)
            console.print(f"[green]Wrote CLI schema:[/green] {destination}")

        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(
                json.dumps(schema, indent=2, ensure_ascii=True, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            console.print(f"[green]Wrote CLI schema:[/green] {output}")
            return

        if write_default:
            return

        typer.echo(json.dumps(schema, indent=2, ensure_ascii=True, sort_keys=True))
