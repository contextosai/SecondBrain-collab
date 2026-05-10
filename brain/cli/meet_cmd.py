"""CLI command: sb meet — meeting-specific capture and extraction."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Optional

import typer

from brain.cli._factory import console, get_capture_store, get_event_log, get_vector_store
from brain.config import get_settings
from brain.ingest.adapters.meeting import capture_from_meeting
from brain.ingest.models import CaptureStatus
from brain.ingest.pipeline import persist_capture, process_capture


def register(app: typer.Typer) -> None:
    @app.command("meet")
    def meet_cmd(
        title: str = typer.Option(..., "--title", "-t", help="Meeting title (required)"),
        file: Optional[Path] = typer.Option(
            None, "--file", "-f", help="Path to transcript/notes file"
        ),
        text: Optional[str] = typer.Option(None, "--text", help="Inline transcript text"),
        project: Optional[str] = typer.Option(None, "--project", "-p", help="Project name"),
        people: Optional[str] = typer.Option(
            None, "--people", help="Comma-separated participant names"
        ),
        tag: Optional[list[str]] = typer.Option(None, "--tag", help="Tags (repeatable)"),
        date: Optional[str] = typer.Option(None, "--date", help="Meeting date (YYYY-MM-DD)"),
        defer: bool = typer.Option(False, "--defer", help="Persist now and process later"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Capture meeting notes/transcript with structured extraction.

        Extracts summary, action items, decisions, and open questions.
        """
        # Resolve transcript text
        if text:
            transcript = text
        elif file:
            if not file.exists():
                console.print(f"[red]File not found:[/red] {file}")
                raise typer.Exit(1)
            transcript = file.read_text(encoding="utf-8")
        elif not sys.stdin.isatty():
            transcript = sys.stdin.read()
        else:
            console.print("[red]Provide --text, --file, or pipe text via stdin.[/red]")
            raise typer.Exit(1)

        if not transcript.strip():
            console.print("[red]Empty transcript.[/red]")
            raise typer.Exit(1)

        people_list = [p.strip() for p in (people or "").split(",") if p.strip()]
        tags = list(tag) if tag else []

        capture = capture_from_meeting(
            transcript,
            title=title,
            people=people_list,
            project=project,
            date=date,
            tags=tags,
        )

        settings = get_settings()
        store = get_capture_store()
        event_log = get_event_log()
        if defer:
            result = persist_capture(
                capture,
                capture_store=store,
                event_log=event_log,
            )
        else:
            result = process_capture(
                capture,
                capture_store=store,
                vault_root=settings.paths.vault,
                event_log=event_log,
                vector_store=get_vector_store(),
                known_people=people_list or None,
                entity_registry_path=settings.capture.entity_registry_path,
            )

        if json_out:
            typer.echo(
                json.dumps(
                    {
                        "capture_id": result.capture_id,
                        "status": result.status.value,
                        "note_id": result.note_id,
                        "vault_path": result.vault_path,
                        "related_note_ids": result.related_note_ids,
                        "related_vault_paths": result.related_vault_paths,
                        "error": result.error,
                        "deferred": defer,
                    },
                    indent=2,
                )
            )
            return

        if result.status == CaptureStatus.FAILED:
            console.print(f"[red]Failed:[/red] {result.error}")
            raise typer.Exit(1)

        if result.status == CaptureStatus.DUPLICATE:
            console.print(f"[yellow]Duplicate[/yellow] of {result.duplicate_of}")
            return

        if defer and result.status == CaptureStatus.PERSISTED:
            console.print(f"[green]Meeting queued[/green] {result.capture_id}")
            return

        console.print(f"[green]Meeting captured[/green] {result.capture_id}")
        if result.vault_path:
            console.print(f"  → vault/{result.vault_path}")

        # Show extracted structure preview
        if result.vault_path:
            vault_file = settings.paths.vault / result.vault_path
            if vault_file.exists():
                _show_meeting_preview(vault_file)


def _show_meeting_preview(vault_path: Path) -> None:
    """Show a brief preview of the meeting note."""
    import frontmatter as fm

    try:
        post = fm.load(str(vault_path))
    except Exception:
        return

    meta = post.metadata
    if meta.get("action_items"):
        console.print(f"\n[bold]Action Items ({len(meta['action_items'])}):[/bold]")
        for item in meta["action_items"][:5]:
            console.print(f"  • {item}")

    if meta.get("decisions"):
        console.print(f"\n[bold]Decisions ({len(meta['decisions'])}):[/bold]")
        for d in meta["decisions"][:5]:
            console.print(f"  • {d}")

    if meta.get("open_questions"):
        console.print(f"\n[bold]Open Questions ({len(meta['open_questions'])}):[/bold]")
        for q in meta["open_questions"][:5]:
            console.print(f"  • {q}")
