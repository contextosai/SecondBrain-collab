"""sb kernel hooks — list registered pre/post tool hooks."""

from __future__ import annotations

import typer
from rich.table import Table

from brain.cli._factory import console


def register_hooks_subcommand(kernel_app: typer.Typer) -> None:
    @kernel_app.command("hooks")
    def kernel_hooks(
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """List registered pre/post tool hooks."""
        from brain.kernel.hook_registry import get_hook_registry

        registry = get_hook_registry()
        entries = registry.list_all()
        if json_out:
            import json

            typer.echo(json.dumps(entries, indent=2))
            return
        table = Table("Pattern", "Kind", "Hook Class", title="Registered Tool Hooks")
        for e in entries:
            table.add_row(e["pattern"], e["kind"], e["hook_class"])
        console.print(table)
