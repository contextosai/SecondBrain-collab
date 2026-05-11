"""sb gcal — Google Calendar integration (list events, ingest)."""

from __future__ import annotations

import json

import typer

from brain.cli._factory import console, get_settings


def register(app: typer.Typer) -> None:
    gcal_app = typer.Typer(help="Google Calendar — read upcoming events via OAuth2.")
    app.add_typer(gcal_app, name="gcal")

    @gcal_app.command("auth")
    def auth(
        no_browser: bool = typer.Option(
            False, "--no-browser", help="Use console auth flow (headless environments)"
        ),
    ) -> None:
        """Authenticate with Google Calendar via OAuth2 browser flow.

        Requires a credentials JSON file from Google Cloud Console.
        Default location: ~/.config/secondbrain/gmail_credentials.json
        (shared with Gmail credentials)

        Example::

            sb gcal auth
        """
        from brain.connectors.gcal import GCalConnector

        settings = get_settings()
        connector = GCalConnector.from_settings(settings.connectors.gcal)
        try:
            with console.status("Opening browser for Google Calendar authentication..."):
                connector.authenticate(no_browser=no_browser)
            console.print("[green]Google Calendar authentication successful.[/green]")
            cals = connector.list_calendars()
            console.print(f"[dim]Found {len(cals)} calendar(s).[/dim]")
        except ImportError as exc:
            from rich.panel import Panel

            console.print(
                Panel(
                    f"{exc}\n\n[dim]Then re-run:[/dim] [bold]sb gcal auth[/bold]",
                    title="[red]Missing dependency[/red]",
                    border_style="red",
                )
            )
            raise typer.Exit(1)
        except Exception as exc:
            console.print(f"[red]Authentication failed: {exc}[/red]")
            raise typer.Exit(1)

    @gcal_app.command("events")
    def events(
        days: int = typer.Option(7, "--days", "-d", help="Number of days ahead to look"),
        calendar: str = typer.Option("primary", "--calendar", "-c", help="Calendar ID"),
        all_calendars: bool = typer.Option(
            False, "--all", help="Fetch from all configured calendars"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output raw JSON"),
    ) -> None:
        """List upcoming Google Calendar events.

        Examples::

            sb gcal events
            sb gcal events --days 14
            sb gcal events --all
        """
        from rich.table import Table

        from brain.connectors.gcal import GCalConnector

        settings = get_settings()
        connector = GCalConnector.from_settings(settings.connectors.gcal)

        try:
            with console.status("Fetching calendar events..."):
                if all_calendars:
                    evts = connector.list_all_calendars_events(days_ahead=days)
                else:
                    evts = connector.list_events(days_ahead=days, calendar_id=calendar)

            if json_out:
                typer.echo(
                    json.dumps(
                        [
                            {
                                "id": e.id,
                                "summary": e.summary,
                                "start": e.start,
                                "end": e.end,
                                "location": e.location,
                                "attendees": e.attendees,
                                "calendar_id": e.calendar_id,
                            }
                            for e in evts
                        ],
                        indent=2,
                    )
                )
                return

            if not evts:
                console.print("[dim]No upcoming events.[/dim]")
                return

            table = Table("Start", "Event", "Location", "Attendees")
            for e in evts:
                start = e.start[:16].replace("T", " ")
                table.add_row(
                    start,
                    e.summary[:40],
                    e.location[:30],
                    str(len(e.attendees)),
                )
            console.print(table)
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

    @gcal_app.command("ingest")
    def ingest(
        days: int = typer.Option(7, "--days", "-d", help="Days ahead to ingest"),
        all_calendars: bool = typer.Option(False, "--all", help="All configured calendars"),
    ) -> None:
        """Ingest upcoming Google Calendar events into SecondBrain memory.

        Events are written as markdown and indexed so they appear in sb ask results.

        Examples::

            sb gcal ingest
            sb gcal ingest --days 14 --all
        """
        import tempfile
        from pathlib import Path

        from brain.cli._factory import get_event_log, get_file_hash_store, get_vector_store
        from brain.connectors.gcal import GCalConnector
        from brain.ingest import IngestOptions, IngestService

        settings = get_settings()
        connector = GCalConnector.from_settings(settings.connectors.gcal)

        try:
            with console.status("Fetching calendar events..."):
                if all_calendars:
                    events = connector.list_all_calendars_events(days_ahead=days)
                else:
                    events = connector.list_events(days_ahead=days)

            if not events:
                console.print("[dim]No events to ingest.[/dim]")
                return

            lines = ["# Google Calendar Events\n"]
            for e in events:
                lines.append(f"## {e.summary}")
                lines.append(f"- **Start**: {e.start}")
                lines.append(f"- **End**: {e.end}")
                if e.location:
                    lines.append(f"- **Location**: {e.location}")
                if e.attendees:
                    lines.append(f"- **Attendees**: {', '.join(e.attendees[:10])}")
                if e.description:
                    lines.append(f"\n{e.description[:500]}")
                lines.append("")

            md = "\n".join(lines)
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".md", prefix="gcal_events_", delete=False, encoding="utf-8"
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
                f"[green]Ingested {len(events)} event(s) → {summary.total_chunks} chunks[/green]"
            )
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

    @gcal_app.command("calendars")
    def calendars(
        json_out: bool = typer.Option(False, "--json", help="Output raw JSON"),
    ) -> None:
        """List all available Google Calendars.

        Example::

            sb gcal calendars
        """
        from rich.table import Table

        from brain.connectors.gcal import GCalConnector

        settings = get_settings()
        connector = GCalConnector.from_settings(settings.connectors.gcal)

        try:
            cals = connector.list_calendars()

            if json_out:
                typer.echo(json.dumps(cals, indent=2))
                return

            table = Table("ID", "Name", "Access Role")
            for c in cals:
                table.add_row(c.get("id", ""), c.get("summary", ""), c.get("accessRole", ""))
            console.print(table)
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
