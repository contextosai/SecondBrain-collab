"""High-level inbox and meeting briefing commands."""

from __future__ import annotations

import json
from typing import Any

import typer

from brain.cli._factory import console, get_settings


def _build_inbox_brief_payload(
    *,
    settings: Any,
    query: str,
    max_messages: int,
    days: int,
    max_events: int,
    all_calendars: bool,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "email_query": query,
        "days": days,
        "summary": {
            "email_count": 0,
            "event_count": 0,
        },
        "sources": [],
        "emails": [],
        "events": [],
    }

    if settings.connectors.gmail.enabled:
        source = {"source": "gmail", "status": "ok", "count": 0}
        try:
            from brain.inbox_state import build_inbox_thread_rows

            email_rows = build_inbox_thread_rows(
                settings=settings,
                query=query,
                max_messages=max_messages,
            )
            payload["emails"] = email_rows
            payload["inbox_threads"] = email_rows
            payload["summary"]["email_count"] = len(email_rows)
            source["count"] = len(email_rows)
        except Exception as exc:
            source["status"] = "error"
            source["error"] = str(exc)
        payload["sources"].append(source)
    else:
        payload["sources"].append(
            {
                "source": "gmail",
                "status": "disabled",
                "count": 0,
            }
        )

    if settings.connectors.gcal.enabled:
        source = {"source": "gcal", "status": "ok", "count": 0}
        try:
            from brain.connectors.gcal import GCalConnector

            connector = GCalConnector.from_settings(settings.connectors.gcal)
            if all_calendars:
                events = connector.list_all_calendars_events(days_ahead=days)
            else:
                events = connector.list_events(days_ahead=days)
            event_rows = [
                {
                    "id": event.id,
                    "summary": event.summary,
                    "start": event.start,
                    "end": event.end,
                    "location": event.location,
                    "attendee_count": len(event.attendees),
                    "attendees": event.attendees,
                    "calendar_id": event.calendar_id,
                    "html_link": event.html_link,
                }
                for event in events[:max_events]
            ]
            payload["events"] = event_rows
            payload["summary"]["event_count"] = len(event_rows)
            source["count"] = len(event_rows)
        except Exception as exc:
            source["status"] = "error"
            source["error"] = str(exc)
        payload["sources"].append(source)
    else:
        payload["sources"].append(
            {
                "source": "gcal",
                "status": "disabled",
                "count": 0,
            }
        )

    return payload


def _render_inbox_brief(payload: dict[str, Any]) -> None:
    summary = payload["summary"]
    console.print("[bold]Inbox Brief[/bold]")
    console.print(
        f"  Email query: {payload['email_query']} | Horizon: {payload['days']} day(s) | "
        f"{summary['email_count']} email(s), {summary['event_count']} upcoming meeting(s)"
    )

    sources = payload.get("sources") or []
    if sources:
        source_parts = []
        for row in sources:
            if row["status"] == "ok":
                source_parts.append(f"{row['source']}: {row['count']}")
            elif row["status"] == "disabled":
                source_parts.append(f"{row['source']}: disabled")
            else:
                source_parts.append(f"{row['source']}: error")
        console.print(f"  Sources: {', '.join(source_parts)}")

    emails = payload.get("emails") or []
    if emails:
        console.print("\n[bold]Priority Email[/bold]")
        for row in emails[:5]:
            line = f"  • {row['subject']} — {row['from']}"
            if row.get("date"):
                line += f" [dim]({row['date']})[/dim]"
            if row.get("waiting_state") == "queued_send":
                line += " [dim](reply queued for send)[/dim]"
            elif row.get("waiting_state") == "sent_reply":
                line += " [dim](reply already sent)[/dim]"
            elif row.get("waiting_state") == "drafted_reply":
                line += " [dim](reply draft ready)[/dim]"
            elif row.get("waiting_state") == "needs_reply":
                line += " [dim](needs reply)[/dim]"
            console.print(line)
            if row.get("snippet"):
                console.print(f"    [dim]{row['snippet'][:140]}[/dim]")
            if row.get("thread_message_count"):
                console.print(
                    "    "
                    f"[dim]thread={row.get('thread_message_count')} latest={row.get('latest_direction') or '-'}[/dim]"  # noqa: E501
                )
            for item in list(row.get("derived_commitments") or [])[:2]:
                due = f" due={item.get('due_hint')}" if item.get("due_hint") else ""
                promoted = (
                    f" promoted={item.get('promoted_commitment_id')}"
                    if item.get("promoted_commitment_id")
                    else ""
                )
                console.print(f"    [dim]commitment: {item.get('title')}{due}{promoted}[/dim]")
    else:
        console.print("\n[dim]No matching email items.[/dim]")

    events = payload.get("events") or []
    if events:
        console.print("\n[bold]Upcoming Meetings[/bold]")
        for row in events[:5]:
            line = f"  • {row['start']} — {row['summary']}"
            if row.get("location"):
                line += f" @ {row['location']}"
            if row.get("attendee_count"):
                line += f" [dim]({row['attendee_count']} attendees)[/dim]"
            console.print(line)
    else:
        console.print("\n[dim]No upcoming meetings in the selected horizon.[/dim]")

    errors = [row for row in sources if row["status"] == "error"]
    if errors:
        console.print("\n[bold]Source Issues[/bold]")
        for row in errors:
            console.print(f"  • {row['source']}: {row.get('error', 'unknown error')}")


def register(app: typer.Typer) -> None:
    inbox_app = typer.Typer(help="Inbox briefing across email and calendar context.")
    app.add_typer(inbox_app, name="inbox")

    @inbox_app.command("brief")
    def inbox_brief(
        query: str = typer.Option("is:unread", "--query", "-q", help="Gmail search query"),
        max_messages: int = typer.Option(
            5, "--max-messages", help="Maximum email items to summarize"
        ),
        days: int = typer.Option(2, "--days", help="Meeting horizon in days"),
        max_events: int = typer.Option(5, "--max-events", help="Maximum events to summarize"),
        all_calendars: bool = typer.Option(
            False, "--all", help="Include all configured Google calendars"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output raw JSON"),
    ) -> None:
        """Summarize inbox and calendar context in one operator-facing brief.

        Examples::

            sb inbox brief
            sb inbox brief --query "label:important newer_than:7d"
            sb inbox brief --days 3 --all
            sb inbox brief --json
        """
        settings = get_settings()
        payload = _build_inbox_brief_payload(
            settings=settings,
            query=query,
            max_messages=max_messages,
            days=days,
            max_events=max_events,
            all_calendars=all_calendars,
        )

        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        _render_inbox_brief(payload)

    @inbox_app.command("promote-commitments")
    def inbox_promote_commitments(
        query: str = typer.Option("is:unread", "--query", "-q", help="Gmail search query"),
        max_messages: int = typer.Option(
            10, "--max-messages", help="Maximum email items to inspect"
        ),
        queue_reminders: bool = typer.Option(
            False,
            "--queue-reminders",
            help="Immediately queue governed reminder approvals for due-soon promoted commitments.",
        ),
        reminder_days_ahead: int = typer.Option(
            2,
            "--reminder-days-ahead",
            min=0,
            help="Only queue reminders for promoted commitments due within this many days.",
        ),
        dry_run: bool = typer.Option(
            False, "--dry-run", help="Preview derived promotions without creating commitments"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output raw JSON"),
    ) -> None:
        """Promote conversation-derived email promises into durable commitments.

        Examples::

            sb inbox promote-commitments
            sb inbox promote-commitments --dry-run
            sb inbox promote-commitments --queue-reminders
            sb inbox promote-commitments --query "label:important newer_than:7d" --json
        """
        settings = get_settings()
        if not settings.connectors.gmail.enabled:
            console.print("[red]Gmail connector is disabled.[/red]")
            raise typer.Exit(1)

        from brain.inbox_state import promote_inbox_commitments

        payload = promote_inbox_commitments(
            settings=settings,
            query=query,
            max_messages=max_messages,
            dry_run=dry_run,
            queue_reminders=queue_reminders,
            reminder_days_ahead=reminder_days_ahead,
        )

        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        console.print("[bold]Inbox Commitment Promotion[/bold]")
        console.print(
            f"  Query: {payload['query']} | scanned={payload['rows_scanned']} "
            f"created={payload['created_count']} existing={payload['existing_count']} "
            f"queued_reminders={payload.get('queued_reminder_count', 0)}"
        )
        if not payload["promotions"]:
            console.print("[dim]No promotable conversation commitments found.[/dim]")
            return
        for row in payload["promotions"][:10]:
            due = f" due={row.get('due_hint')}" if row.get("due_hint") else ""
            commitment_id = f" -> {row.get('commitment_id')}" if row.get("commitment_id") else ""
            reminder = (
                f" reminder={row.get('reminder_action_id')}"
                if row.get("reminder_action_id")
                else ""
            )
            console.print(
                f"  • {row.get('status')}: {row.get('commitment_title')}{due}{commitment_id}{reminder}"  # noqa: E501
            )
