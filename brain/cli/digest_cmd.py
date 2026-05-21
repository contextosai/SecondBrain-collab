"""``sb digest`` — proactive surface for the second brain."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.table import Table

from brain.cli._factory import console, get_artifact_store
from brain.cli.open_loops import _get_karma_pending_actions, _loop_dedup_key
from brain.config import get_settings
from brain.digest import build_morning_digest


def register(app: typer.Typer) -> None:
    digest_app = typer.Typer(help="Proactive briefings from the second brain.")
    app.add_typer(digest_app, name="digest")

    @digest_app.command("morning")
    def morning(
        vault_path: Path | None = typer.Option(
            None, "--vault", "-v", help="Vault path (defaults to settings.paths.vault)."
        ),
        stale_days: int = typer.Option(
            14, "--stale-days", help="Days before a commitment counts as stale."
        ),
        top: int = typer.Option(5, "--top", help="Max stale commitments to surface."),
        capture_window: int = typer.Option(
            7, "--capture-window", help="Days of capture activity to summarise."
        ),
    ) -> None:
        """Today's briefing: stale commitments, pending actions, capture pulse."""
        settings = get_settings()
        vp = Path(vault_path) if vault_path else settings.paths.vault
        if not vp.exists():
            console.print(f"[red]Vault not found:[/red] {vp}")
            raise typer.Exit(1)

        try:
            store = get_artifact_store()
            loops = store.list_open_loops(limit=500)
        except Exception:
            loops = []

        karma = _get_karma_pending_actions()

        digest = build_morning_digest(
            vp,
            stale_days=stale_days,
            capture_window_days=capture_window,
            top_n=top,
            open_loops=loops,
            karma_actions=karma,
            dedup_key_fn=_loop_dedup_key,
        )

        console.print(f"[bold cyan]SecondBrain morning digest[/bold cyan]  {digest.generated_at}")

        if digest.days_since_last_meeting is not None and digest.days_since_last_meeting >= 14:
            console.print(
                f"[yellow]⚠ Last meeting captured "
                f"{digest.days_since_last_meeting} days ago.[/yellow]"
            )

        if digest.stale_commitments:
            console.print()
            table = Table(title=f"Stale commitments (> {stale_days}d)", show_lines=True)
            table.add_column("Age", justify="right", style="red")
            table.add_column("Commitment", style="yellow")
            table.add_column("Source", style="dim", max_width=40)
            for c in digest.stale_commitments:
                src = Path(c.source_file).name if c.source_file else "—"
                table.add_row(f"{c.age_days}d", c.body[:90], src)
            console.print(table)
        else:
            console.print(f"\n[green]No stale commitments older than {stale_days} days.[/green]")

        if digest.karma_actions:
            console.print()
            table = Table(title="Karma next-actions", show_lines=True)
            table.add_column("ID", style="cyan", max_width=10)
            table.add_column("Source", style="dim")
            table.add_column("Action", style="yellow")
            table.add_column("Due", style="red", max_width=12)
            for a in digest.karma_actions[:10]:
                table.add_row(a.id[:8], a.source, a.description[:80], a.due_date or "")
            console.print(table)

        if digest.capture_pulse:
            console.print()
            table = Table(
                title=f"Capture pulse (last {capture_window}d)", show_lines=False
            )
            table.add_column("Folder", style="cyan")
            table.add_column("Notes", justify="right", style="white")
            for p in digest.capture_pulse[:10]:
                table.add_row(p.folder, str(p.count))
            console.print(table)

        if digest.is_empty():
            console.print("[dim]Nothing to surface. Either you're on top of everything "
                          "or nothing has been captured.[/dim]")
