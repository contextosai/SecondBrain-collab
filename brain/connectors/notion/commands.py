"""CLI commands for `sb notion` subgroup."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer

from brain.cli._factory import console, _ensure_initialized


def register(notion_app: typer.Typer) -> None:
    """Register all ``sb notion`` subcommands onto the provided Typer app."""

    @notion_app.command("sync")
    def notion_sync(
        mode: str = typer.Option(
            "pull",
            "--mode",
            help="Sync mode: pull | round-trip",
        ),
        page_id: Optional[list[str]] = typer.Option(
            None, "--page-id", help="Specific page IDs for round-trip mode"
        ),
        json_out: bool = typer.Option(False, "--json"),
        write_vault: bool = typer.Option(True, "--write-vault/--no-write-vault"),
        dry_run: bool = typer.Option(False, "--dry-run"),
    ) -> None:
        """Pull Notion pages into the vault (incremental or selective)."""
        from brain.connectors.notion.auth import NotionAuth
        from brain.connectors.notion.sync import NotionSyncEngine
        from brain.connectors.state import ConnectorStateStore

        settings = _ensure_initialized()
        token_env = settings.connectors.notion.token_env
        auth = NotionAuth.from_env(token_env)

        if not auth.is_configured():
            console.print(f"[red]Notion token not set.[/red] Set ${token_env} in your environment.")
            raise typer.Exit(1)

        state_db = settings.paths.state_dir / "connector_state.db"
        state_store = ConnectorStateStore(state_db)

        engine = NotionSyncEngine(
            auth,
            root_page_ids=list(settings.connectors.notion.root_pages or []),
            state_store=state_store,
        )

        if dry_run:
            console.print("[dim]Dry run — no changes will be written.[/dim]")

        if mode == "round-trip" and page_id:
            items = engine.selective_round_trip(list(page_id))
        else:
            items = engine.pull_index()

        if json_out:
            typer.echo(
                json.dumps(
                    [
                        {
                            "title": it.title,
                            "source_id": it.source_id,
                            "source_url": it.source_url,
                        }
                        for it in items
                    ],
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return

        if not items:
            console.print("[dim]No new pages since last sync.[/dim]")
            return

        if write_vault and not dry_run:
            paths = engine.write_items_to_vault(items, settings.paths.vault)
            console.print(
                f"[green]✓[/green] Synced {len(items)} page(s) → {len(paths)} vault file(s)"
            )
        else:
            console.print(f"Found {len(items)} page(s) (vault write skipped)")
            for item in items[:10]:
                console.print(f"  • {item.title}")
            if len(items) > 10:
                console.print(f"  … and {len(items) - 10} more")

    @notion_app.command("status")
    def notion_status(
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Show sync state for all tracked Notion pages."""
        from brain.connectors.notion.store import NotionSyncStore

        settings = _ensure_initialized()
        db_path = settings.paths.state_dir / "notion_sync.db"

        if not db_path.exists():
            if json_out:
                typer.echo(json.dumps({"pages": []}))
            else:
                console.print("[dim]No sync state found. Run `sb notion sync` first.[/dim]")
            return

        store = NotionSyncStore(db_path)
        records = store.list_records()

        if json_out:
            typer.echo(json.dumps({"pages": records}, indent=2, ensure_ascii=False))
            return

        if not records:
            console.print("[dim]No pages tracked yet.[/dim]")
            return

        console.print(f"[bold]Tracked pages:[/bold] {len(records)}")
        for rec in records[:20]:
            pid = rec["page_id"]
            mode = rec["sync_mode"]
            edited = rec["last_edited_time"][:10] if rec["last_edited_time"] else "-"
            console.print(f"  [cyan]{pid[:8]}…[/cyan] mode={mode} last_edited={edited}")
        if len(records) > 20:
            console.print(f"  … and {len(records) - 20} more")

    @notion_app.command("push")
    def notion_push(
        page_id: str = typer.Argument(..., help="Target Notion page ID"),
        content_file: Optional[Path] = typer.Option(
            None, "--file", "-f", help="Markdown file to push (reads stdin if omitted)"
        ),
        dry_run: bool = typer.Option(False, "--dry-run"),
    ) -> None:
        """Append local markdown content to a Notion page (write_enabled required)."""
        from brain.connectors.notion.auth import NotionAuth
        from brain.connectors.notion.client import NotionRESTClient
        from brain.connectors.notion.markdown import markdown_to_blocks

        settings = _ensure_initialized()
        auth = NotionAuth.from_env(settings.connectors.notion.token_env)

        if not auth.is_configured():
            console.print("[red]Notion token not set.[/red]")
            raise typer.Exit(1)

        if content_file:
            content_md = content_file.read_text(encoding="utf-8")
        else:
            import sys

            content_md = sys.stdin.read()

        blocks = markdown_to_blocks(content_md)
        console.print(f"Pushing {len(blocks)} block(s) to page {page_id}")

        if dry_run:
            console.print("[dim]Dry run — nothing written.[/dim]")
            return

        client = NotionRESTClient(auth)
        client.append_block_children(page_id, blocks)
        console.print("[green]✓[/green] Done")

    @notion_app.command("webhook-serve")
    def notion_webhook_serve(
        host: str = typer.Option("127.0.0.1", "--host"),
        port: int = typer.Option(8765, "--port"),
        secret: str = typer.Option("", "--secret", envvar="NOTION_WEBHOOK_SECRET"),
    ) -> None:
        """Start the Notion webhook receiver server."""
        from brain.connectors.notion.auth import NotionAuth
        from brain.connectors.notion.client import NotionRESTClient
        from brain.connectors.notion.store import NotionSyncStore
        from brain.connectors.notion.webhook_server import NotionWebhookServer

        settings = _ensure_initialized()
        auth = NotionAuth.from_env(settings.connectors.notion.token_env)
        db_path = settings.paths.state_dir / "notion_sync.db"

        def _on_change(page_id: str, data: dict) -> None:
            console.print(f"[green]↺[/green] Page changed: {page_id}")

        server = NotionWebhookServer(
            signing_secret=secret,
            rest_client=NotionRESTClient(auth),
            sync_store=NotionSyncStore(db_path),
            on_change=_on_change,
        )
        console.print(f"Notion webhook server starting on {host}:{port}")
        server.start(host=host, port=port)
