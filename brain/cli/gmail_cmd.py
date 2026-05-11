"""sb gmail — Gmail integration (list, fetch, send, ingest)."""

from __future__ import annotations

import json
import logging

import typer
from rich.table import Table

from brain.cli._factory import console, get_settings

logger = logging.getLogger(__name__)


def register(app: typer.Typer) -> None:
    gmail_app = typer.Typer(help="Gmail — read and send email via Google OAuth2.")
    app.add_typer(gmail_app, name="gmail")

    @gmail_app.command("auth")
    def auth(
        no_browser: bool = typer.Option(
            False, "--no-browser", help="Use console auth flow (headless environments)"
        ),
    ) -> None:
        """Authenticate with Gmail via OAuth2 browser flow.

        Requires a credentials JSON file from Google Cloud Console.
        Default location: ~/.config/secondbrain/gmail_credentials.json

        Example::

            sb gmail auth
            sb gmail auth --no-browser
        """
        from brain.connectors.gmail import GmailConnector

        settings = get_settings()
        connector = GmailConnector.from_settings(settings.connectors.gmail)
        try:
            with console.status("Opening browser for Gmail authentication..."):
                connector.authenticate(no_browser=no_browser)
            console.print("[green]Gmail authentication successful.[/green]")
            profile = connector.get_profile()
            console.print(f"[dim]Authenticated as: {profile.get('emailAddress')}[/dim]")
        except ImportError as exc:
            from rich.panel import Panel

            console.print(
                Panel(
                    f"{exc}\n\n[dim]Then re-run:[/dim] [bold]sb gmail auth[/bold]",
                    title="[red]Missing dependency[/red]",
                    border_style="red",
                )
            )
            raise typer.Exit(1)
        except Exception as exc:
            console.print(f"[red]Authentication failed: {exc}[/red]")
            raise typer.Exit(1)

    @gmail_app.command("list")
    def list_messages(
        query: str = typer.Option("", "--query", "-q", help="Gmail search query"),
        max_results: int = typer.Option(20, "--max", "-n", help="Maximum messages to list"),
        json_out: bool = typer.Option(False, "--json", help="Output raw JSON"),
    ) -> None:
        """List recent Gmail messages.

        Examples::

            sb gmail list
            sb gmail list --query "is:unread" --max 10
            sb gmail list --query "from:alice@example.com"
        """
        from brain.connectors.gmail import GmailConnector

        settings = get_settings()
        connector = GmailConnector.from_settings(settings.connectors.gmail)

        try:
            with console.status("Fetching messages..."):
                messages = connector.list_messages(max_results=max_results, query=query)

            if json_out:
                typer.echo(json.dumps(messages, indent=2))
                return

            if not messages:
                console.print("[dim]No messages found.[/dim]")
                return

            # Fetch details for display
            table = Table("ID", "From", "Subject", "Date", "Snippet")
            for m in messages[:max_results]:
                try:
                    detail = connector.get_message(m["id"])
                    table.add_row(
                        detail.id[:8],
                        detail.sender[:30],
                        detail.subject[:40],
                        detail.date[:16],
                        detail.snippet[:50],
                    )
                except Exception:
                    table.add_row(m["id"][:8], "", "", "", "")
            console.print(table)
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

    @gmail_app.command("fetch")
    def fetch(
        message_id: str = typer.Argument(..., help="Gmail message ID"),
        json_out: bool = typer.Option(False, "--json", help="Output raw JSON"),
    ) -> None:
        """Fetch full details of a Gmail message.

        Example::

            sb gmail fetch 18abc123def
        """
        from brain.connectors.gmail import GmailConnector

        settings = get_settings()
        connector = GmailConnector.from_settings(settings.connectors.gmail)

        try:
            with console.status("Fetching message..."):
                msg = connector.get_message(message_id)

            if json_out:
                typer.echo(
                    json.dumps(
                        {
                            "id": msg.id,
                            "subject": msg.subject,
                            "from": msg.sender,
                            "to": msg.recipient,
                            "date": msg.date,
                            "body": msg.body_text,
                            "labels": msg.labels,
                        },
                        indent=2,
                    )
                )
                return

            console.print(f"[bold]From:[/bold] {msg.sender}")
            console.print(f"[bold]To:[/bold] {msg.recipient}")
            console.print(f"[bold]Subject:[/bold] {msg.subject}")
            console.print(f"[bold]Date:[/bold] {msg.date}")
            console.print(f"[bold]Labels:[/bold] {', '.join(msg.labels)}")
            console.rule("Body")
            console.print(msg.body_text[:2000])
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

    @gmail_app.command("ingest")
    def ingest(
        query: str = typer.Option(
            "", "--query", "-q", help="Gmail search query (e.g. 'is:unread')"
        ),
        max_results: int = typer.Option(20, "--max", "-n", help="Max messages to ingest"),
        label: str = typer.Option("", "--label", help="Optional label filter (e.g. 'INBOX')"),
    ) -> None:
        """Ingest recent Gmail messages into SecondBrain memory.

        Messages are written as temporary markdown and run through the
        ingest pipeline so they become searchable via sb ask.

        Examples::

            sb gmail ingest
            sb gmail ingest --query "is:unread" --max 10
            sb gmail ingest --query "from:boss@example.com"
        """
        import tempfile
        from pathlib import Path

        from brain.cli._factory import get_event_log, get_file_hash_store, get_vector_store
        from brain.connectors.gmail import GmailConnector
        from brain.ingest import IngestOptions, IngestService

        settings = get_settings()
        connector = GmailConnector.from_settings(settings.connectors.gmail)

        try:
            with console.status("Fetching messages..."):
                msgs_meta = connector.list_messages(
                    max_results=max_results,
                    query=query,
                    label_ids=[label] if label else None,
                )

            if not msgs_meta:
                console.print("[dim]No messages to ingest.[/dim]")
                return

            console.print(f"[dim]Fetching {len(msgs_meta)} message(s)...[/dim]")
            lines = ["# Gmail Messages\n"]
            for meta in msgs_meta:
                try:
                    msg = connector.get_message(meta["id"])
                    lines.append(f"## {msg.subject}")
                    lines.append(f"- **From**: {msg.sender}")
                    lines.append(f"- **Date**: {msg.date}")
                    lines.append(f"- **Labels**: {', '.join(msg.labels)}")
                    if msg.body_text:
                        lines.append(f"\n{msg.body_text[:1000]}")
                    lines.append("")
                except Exception as exc:
                    logger.debug("Skip message %s: %s", meta["id"], exc)

            md = "\n".join(lines)

            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".md", prefix="gmail_messages_", delete=False, encoding="utf-8"
            ) as f:
                f.write(md)
                tmp_path = Path(f.name)

            svc = IngestService(get_vector_store(), get_file_hash_store(), get_event_log())
            opts = IngestOptions(
                supported_extensions=(".md",),
                recursive=False,
                incremental=False,
                force=True,
                max_chunk_size=settings.chunking.max_chunk_size,
                overlap=settings.chunking.overlap,
            )
            summary = svc.ingest_path(tmp_path, opts)
            tmp_path.unlink(missing_ok=True)

            console.print(
                f"[green]Ingested {len(msgs_meta)} email(s) → {summary.total_chunks} chunks[/green]"
            )
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

    @gmail_app.command("profile")
    def profile() -> None:
        """Show the authenticated Gmail account profile.

        Example::

            sb gmail profile
        """
        from brain.connectors.gmail import GmailConnector

        settings = get_settings()
        connector = GmailConnector.from_settings(settings.connectors.gmail)

        try:
            p = connector.get_profile()
            console.print(f"[bold]Email:[/bold] {p.get('emailAddress')}")
            console.print(f"[bold]Messages total:[/bold] {p.get('messagesTotal')}")
            console.print(f"[bold]Threads total:[/bold] {p.get('threadsTotal')}")
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
