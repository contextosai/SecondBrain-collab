"""``sb workspace-context`` CLI — manage the standing workspace context file.

See :mod:`brain.superpowers.workspace_context` for the semantics.
"""

from __future__ import annotations

import os
import shutil
import subprocess

import typer

from brain.cli._factory import console
from brain.superpowers.workspace_context import (
    is_enabled,
    load_workspace_context,
    render_block,
    workspace_context_path,
)


def register(app: typer.Typer) -> None:
    @app.command("path")
    def wc_path() -> None:
        """Print the resolved workspace-context file path."""
        typer.echo(str(workspace_context_path()))

    @app.command("show")
    def wc_show(
        rendered: bool = typer.Option(
            False,
            "--rendered",
            help="Show the rendered block as it is injected into bridge prompts.",
        ),
    ) -> None:
        """Show the current workspace-context content (or the rendered block)."""
        if not is_enabled():
            console.print(
                "[yellow]Workspace context is DISABLED via SB_WORKSPACE_CONTEXT_DISABLED.[/yellow]"
            )
            raise typer.Exit(0)

        path = workspace_context_path()
        if not path.exists():
            console.print(f"[dim]No workspace-context file at {path}[/dim]")
            console.print(
                "[dim]Create one with `sb workspace-context edit` "
                "to share standing instructions with every bridge call.[/dim]"
            )
            raise typer.Exit(0)

        content = load_workspace_context()
        if rendered:
            block = render_block(content)
            console.print(block or "[dim](empty)[/dim]")
            return

        console.print(f"[dim]# {path}[/dim]\n")
        console.print(content if content else "[dim](empty)[/dim]")

    @app.command("edit")
    def wc_edit(
        editor: str = typer.Option(
            "",
            "--editor",
            "-e",
            help="Editor binary (defaults to $VISUAL, $EDITOR, or vi).",
        ),
    ) -> None:
        """Open the workspace-context file in $EDITOR (creates it if missing)."""
        path = workspace_context_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text(
                "# Workspace Context\n\n"
                "# These notes are prepended to every bridge invocation.\n"
                "# Keep them short, stable, and high-signal. "
                "Rotate out anything task-specific — that belongs in a skill.\n\n",
                encoding="utf-8",
            )

        chosen = (
            editor
            or os.environ.get("VISUAL")
            or os.environ.get("EDITOR")
            or ("vi" if shutil.which("vi") else "")
        )
        if not chosen:
            console.print("[red]No editor available.[/red] Set $EDITOR or pass --editor <binary>.")
            raise typer.Exit(1)

        try:
            subprocess.run([chosen, str(path)], check=False)
        except FileNotFoundError:
            console.print(f"[red]Editor not found: {chosen}[/red]")
            raise typer.Exit(1)

    @app.command("set")
    def wc_set(
        content: str = typer.Argument(
            ..., help="Full content to write (replaces any existing file)."
        ),
    ) -> None:
        """Overwrite the workspace-context file with the provided content."""
        path = workspace_context_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content.strip() + "\n", encoding="utf-8")
        console.print(f"[green]Wrote {len(content)} chars to[/green] {path}")

    @app.command("clear")
    def wc_clear(
        yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation."),
    ) -> None:
        """Delete the workspace-context file."""
        path = workspace_context_path()
        if not path.exists():
            console.print("[dim]No workspace-context file to remove.[/dim]")
            return
        if not yes:
            if not typer.confirm(f"Delete {path}?"):
                raise typer.Exit(1)
        path.unlink()
        console.print(f"[green]Removed[/green] {path}")

    @app.command("status")
    def wc_status() -> None:
        """Summarise whether workspace context is active, where it lives, how big it is."""
        path = workspace_context_path()
        enabled = is_enabled()
        exists = path.exists()
        size = 0
        preview = ""
        if exists:
            try:
                content = path.read_text(encoding="utf-8")
                size = len(content)
                preview = content.strip().splitlines()[0][:80] if content.strip() else ""
            except OSError:
                pass
        console.print(f"[bold]path[/bold]:    {path}")
        console.print(f"[bold]enabled[/bold]: {enabled}")
        console.print(f"[bold]exists[/bold]:  {exists}")
        console.print(f"[bold]size[/bold]:    {size} chars")
        if preview:
            console.print(f"[bold]first[/bold]:   {preview}")
