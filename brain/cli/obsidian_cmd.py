"""sb obsidian — Obsidian vault sync and ingest."""

from __future__ import annotations

from pathlib import Path

import typer

from brain.cli._factory import console, get_settings


def register(app: typer.Typer) -> None:
    obsidian_app = typer.Typer(help="Obsidian — sync and ingest your vault.")
    app.add_typer(obsidian_app, name="obsidian")

    @obsidian_app.command("status")
    def status(
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Show Obsidian vault status (note count, tags, last note).

        Example::

            sb obsidian status
        """
        import json

        from brain.connectors.obsidian import ObsidianConnector

        settings = get_settings()
        connector = ObsidianConnector.from_settings(settings.connectors.obsidian)
        summary = connector.summary()

        if json_out:
            typer.echo(json.dumps(summary, indent=2))
            return

        if not summary.get("available"):
            console.print(
                f"[red]Obsidian vault not found:[/red] {summary['vault_path']}\n"
                "Set connectors.obsidian.vault_path in your config."
            )
            return

        console.print(f"[bold]Obsidian Vault:[/bold] {summary['vault_path']}")
        console.print(f"  Notes:      {summary['note_count']}")
        console.print(f"  Total size: {summary['total_size_kb']} KB")
        if summary.get("newest_note"):
            console.print(f"  Latest:     {summary['newest_note']}")
        if summary.get("top_tags"):
            tags = ", ".join(f"#{t['tag']}({t['count']})" for t in summary["top_tags"][:5])
            console.print(f"  Top tags:   {tags}")

    @obsidian_app.command("ingest")
    def ingest(
        incremental: bool = typer.Option(
            False,
            "--incremental",
            help="Only ingest notes modified in the last 24h",
        ),
        hours: int = typer.Option(
            24,
            "--hours",
            help="Hours back for incremental ingest",
        ),
    ) -> None:
        """Ingest your Obsidian vault into SecondBrain memory.

        Examples::

            sb obsidian ingest
            sb obsidian ingest --incremental
            sb obsidian ingest --incremental --hours 48
        """
        from datetime import datetime, timedelta, timezone

        from brain.cli._factory import get_event_log, get_file_hash_store, get_vector_store
        from brain.connectors.obsidian import ObsidianConnector
        from brain.ingest import IngestOptions, IngestService

        settings = get_settings()
        connector = ObsidianConnector.from_settings(settings.connectors.obsidian)

        if not connector.is_available():
            console.print(
                "[red]Obsidian vault not found.[/red] "
                "Set connectors.obsidian.vault_path in your config."
            )
            raise typer.Exit(1)

        modified_since = None
        if incremental:
            modified_since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
                hours=hours
            )

        try:
            svc = IngestService(get_vector_store(), get_file_hash_store(), get_event_log())
            opts = IngestOptions(
                supported_extensions=(".md", ".canvas"),
                recursive=True,
                incremental=not incremental,  # incremental handled by connector
                force=incremental,
                max_chunk_size=settings.chunking.max_chunk_size,
                overlap=settings.chunking.overlap,
                trusted_root=Path(settings.connectors.obsidian.vault_path).expanduser(),
            )

            with console.status(
                "[bold green]Ingesting Obsidian vault...[/bold green]"
                + (" (incremental)" if incremental else "")
            ):
                summary = connector.ingest_all(svc, opts, modified_since=modified_since)

            console.print(
                f"[green]Obsidian ingest complete:[/green] "
                f"{summary.indexed_count} indexed, "
                f"{summary.skipped_count} skipped, "
                f"{summary.error_count} errors, "
                f"{summary.total_chunks} chunks"
            )
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

    @obsidian_app.command("watch")
    def watch(
        interval: int = typer.Option(300, "--interval", "-i", help="Poll interval in seconds"),
        hours: int = typer.Option(1, "--hours", help="Hours back for each poll"),
    ) -> None:
        """Watch Obsidian vault and ingest modified notes periodically (blocking).

        Polls every --interval seconds and ingests any notes modified in the
        last --hours hours.

        Example::

            sb obsidian watch
            sb obsidian watch --interval 60 --hours 2
        """
        import time
        from datetime import datetime, timedelta, timezone

        from brain.cli._factory import get_event_log, get_file_hash_store, get_vector_store
        from brain.connectors.obsidian import ObsidianConnector
        from brain.ingest import IngestOptions, IngestService

        settings = get_settings()
        connector = ObsidianConnector.from_settings(settings.connectors.obsidian)

        if not connector.is_available():
            console.print("[red]Obsidian vault not found.[/red]")
            raise typer.Exit(1)

        console.print(
            f"[bold]Watching Obsidian vault every {interval}s "
            f"(last {hours}h window).[/bold]  Press Ctrl+C to stop."
        )

        svc = IngestService(get_vector_store(), get_file_hash_store(), get_event_log())
        opts = IngestOptions(
            supported_extensions=(".md", ".canvas"),
            recursive=True,
            incremental=False,
            force=True,
            max_chunk_size=settings.chunking.max_chunk_size,
            overlap=settings.chunking.overlap,
            trusted_root=Path(settings.connectors.obsidian.vault_path).expanduser(),
        )

        try:
            while True:
                modified_since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
                    hours=hours
                )
                try:
                    summary = connector.ingest_all(svc, opts, modified_since=modified_since)
                    if summary.indexed_count > 0:
                        console.print(
                            f"[green]{datetime.now().strftime('%H:%M:%S')}[/green] "
                            f"Ingested {summary.indexed_count} notes ({summary.total_chunks} chunks)"  # noqa: E501
                        )
                except Exception as exc:
                    console.print(f"[yellow]Ingest error: {exc}[/yellow]")
                time.sleep(interval)
        except KeyboardInterrupt:
            console.print("\n[yellow]Obsidian watcher stopped.[/yellow]")
