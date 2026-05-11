"""CLI for local Apple Mail/Calendar/Reminders integration."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

import typer

from brain.apple.providers import AppleProviderError
from brain.cli._factory import (
    console,
    get_apple_service,
    get_capture_store,
    get_event_log,
    get_vector_store,
)
from brain.config import get_settings
from brain.ingest.adapters import (
    capture_from_apple_calendar_event,
    capture_from_apple_mail,
    capture_from_apple_reminder,
    capture_from_next_meeting_context,
)
from brain.ingest.pipeline import persist_capture, process_capture
from brain.time_policy import format_human_datetime, parse_user_datetime


def _get_cli_apple_service():
    try:
        return get_apple_service(preferred_provider="native")
    except TypeError:
        return get_apple_service()


def _mail_index_ready(service) -> bool:
    payload = service.index_status()
    return int(payload.get("total_messages") or 0) > 0


def _require_mail_index(service) -> None:
    if _mail_index_ready(service):
        return
    console.print(
        "[red]Apple Mail CLI defaults to the local mail index for responsiveness. "
        "Run `sb apple index rebuild --days 30` first, or pass `--live` for a direct Apple Mail query.[/red]"  # noqa: E501
    )
    raise typer.Exit(1)


def _format_display_datetime(value: datetime | str | None) -> str:
    if value is None or value == "":
        return "-"
    dt = (
        value
        if isinstance(value, datetime)
        else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    )
    return format_human_datetime(dt, get_settings())


def register(apple_app: typer.Typer) -> None:
    @apple_app.command("health")
    def apple_health(
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        payload = service.health().model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[bold]Provider:[/bold] {payload.get('provider')} state={payload.get('state')}"
        )
        for issue in payload.get("issues", []):
            console.print(f"- [{issue.get('severity')}] {issue.get('message')}")

    mail_app = typer.Typer(help="Local Apple Mail operations.")
    apple_app.add_typer(mail_app, name="mail")

    @mail_app.command("search")
    def apple_mail_search(
        query: str = typer.Argument(..., help="Search query"),
        account: Optional[str] = typer.Option(None, "--account"),
        mailbox: Optional[str] = typer.Option(None, "--mailbox"),
        unread_only: bool = typer.Option(False, "--unread-only"),
        flagged_only: bool = typer.Option(False, "--flagged-only"),
        sender: Optional[str] = typer.Option(None, "--sender"),
        subject: Optional[str] = typer.Option(None, "--subject"),
        date_from: Optional[str] = typer.Option(None, "--date-from", help="ISO date/time"),
        date_to: Optional[str] = typer.Option(None, "--date-to", help="ISO date/time"),
        limit: int = typer.Option(20, "--limit"),
        live: bool = typer.Option(
            False,
            "--live",
            help="Query Apple Mail directly instead of using the local mail index.",
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        try:
            if live:
                result = service.search_mail(
                    query,
                    account=account,
                    mailbox=mailbox,
                    unread_only=True if unread_only else None,
                    flagged_only=True if flagged_only else None,
                    sender=sender,
                    subject=subject,
                    date_from=_parse_iso(date_from),
                    date_to=_parse_iso(date_to),
                    limit=limit,
                )
            else:
                _require_mail_index(service)
                result = service.search_local_mail_index(
                    query,
                    account=account,
                    mailbox=mailbox,
                    unread_only=True if unread_only else None,
                    flagged_only=True if flagged_only else None,
                    sender=sender,
                    subject=subject,
                    date_from=_parse_iso(date_from),
                    date_to=_parse_iso(date_to),
                    limit=limit,
                )
        except AppleProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = result.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[bold]Provider:[/bold] {payload.get('provider')}  [bold]Matches:[/bold] {len(payload.get('messages', []))}"  # noqa: E501
        )
        for item in result.messages:
            console.print(
                f"- {item.subject} | {(item.sender.email or item.sender.display_name or '')} | "
                f"unread={item.unread} | {_format_display_datetime(item.received_at)}"
            )

    @mail_app.command("mailboxes")
    def apple_mailboxes(
        account: Optional[str] = typer.Option(None, "--account"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        try:
            payload = [
                item.model_dump(mode="json") for item in service.list_mailboxes(account=account)
            ]
        except AppleProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not payload:
            console.print("[dim]No mailboxes found.[/dim]")
            return
        for item in payload:
            console.print(f"- {item.get('account_name') or '-'} / {item.get('name')}")

    @mail_app.command("get")
    def apple_mail_get(
        identifier: str = typer.Argument(..., help="Message id or stable local reference"),
        live: bool = typer.Option(
            False,
            "--live",
            help="Query Apple Mail directly instead of using the local mail index.",
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        try:
            if live:
                message = service.get_message(identifier)
            else:
                _require_mail_index(service)
                message = service.get_indexed_message(identifier)
        except AppleProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = message.model_dump(mode="json") if message is not None else {}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not message:
            console.print("[dim]Message not found.[/dim]")
            return
        console.print(f"[bold]{message.subject or '(no subject)'}[/bold]")
        console.print(f"Sender: {message.sender.email or message.sender.display_name or '-'}")
        console.print(f"Mailbox: {message.mailbox or '-'}")
        console.print(f"Received: {_format_display_datetime(message.received_at)}")
        if message.body_preview:
            console.print(message.body_preview)

    @mail_app.command("ingest")
    def apple_mail_ingest(
        identifier: str = typer.Argument(..., help="Message id or stable local reference"),
        project: Optional[str] = typer.Option(None, "--project"),
        tag: Optional[list[str]] = typer.Option(None, "--tag", help="Tags (repeatable)"),
        defer: bool = typer.Option(
            False, "--defer", help="Persist capture immediately and process later"
        ),
        live: bool = typer.Option(
            False,
            "--live",
            help="Query Apple Mail directly instead of using the local mail index.",
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        try:
            if live:
                message = service.get_message(identifier)
            else:
                _require_mail_index(service)
                message = service.get_indexed_message(identifier)
        except AppleProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        if message is None:
            console.print("[dim]Message not found.[/dim]")
            raise typer.Exit(1)
        capture = capture_from_apple_mail(message, tags=tag, project=project)
        _emit_ingest_result(_ingest_capture(capture, defer=defer), json_out=json_out)

    @mail_app.command("ingest-search")
    def apple_mail_ingest_search(
        query: str = typer.Argument(..., help="Search query"),
        account: Optional[str] = typer.Option(None, "--account"),
        mailbox: Optional[str] = typer.Option(None, "--mailbox"),
        unread_only: bool = typer.Option(False, "--unread-only"),
        flagged_only: bool = typer.Option(False, "--flagged-only"),
        sender: Optional[str] = typer.Option(None, "--sender"),
        subject: Optional[str] = typer.Option(None, "--subject"),
        date_from: Optional[str] = typer.Option(None, "--date-from", help="ISO date/time"),
        date_to: Optional[str] = typer.Option(None, "--date-to", help="ISO date/time"),
        limit: int = typer.Option(5, "--limit", min=1, max=50),
        project: Optional[str] = typer.Option(None, "--project"),
        tag: Optional[list[str]] = typer.Option(None, "--tag", help="Tags (repeatable)"),
        defer: bool = typer.Option(
            False, "--defer", help="Persist captures immediately and process later"
        ),
        live: bool = typer.Option(
            False,
            "--live",
            help="Query Apple Mail directly instead of using the local mail index.",
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        try:
            if live:
                result = service.search_mail(
                    query,
                    account=account,
                    mailbox=mailbox,
                    unread_only=True if unread_only else None,
                    flagged_only=True if flagged_only else None,
                    sender=sender,
                    subject=subject,
                    date_from=_parse_iso(date_from),
                    date_to=_parse_iso(date_to),
                    limit=limit,
                )
            else:
                _require_mail_index(service)
                result = service.search_local_mail_index(
                    query,
                    account=account,
                    mailbox=mailbox,
                    unread_only=True if unread_only else None,
                    flagged_only=True if flagged_only else None,
                    sender=sender,
                    subject=subject,
                    date_from=_parse_iso(date_from),
                    date_to=_parse_iso(date_to),
                    limit=limit,
                )
        except AppleProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = [
            _ingest_capture(
                capture_from_apple_mail(message, tags=tag, project=project), defer=defer
            )
            for message in result.messages
        ]
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not payload:
            console.print("[dim]No messages matched the search.[/dim]")
            return
        console.print(f"[bold]Ingested:[/bold] {len(payload)} mail capture(s)")
        for item in payload:
            console.print(
                f"- {item.get('capture_id')} | {item.get('status')} | {item.get('vault_path') or '-'}"  # noqa: E501
            )

    @mail_app.command("ingest-flagged")
    def apple_mail_ingest_flagged(
        days: int = typer.Option(
            14,
            "--days",
            min=1,
            max=365,
            help="Only include flagged mail from this many recent days",
        ),
        account: Optional[str] = typer.Option(None, "--account"),
        mailbox: Optional[str] = typer.Option(None, "--mailbox"),
        limit: int = typer.Option(20, "--limit", min=1, max=200),
        project: Optional[str] = typer.Option(None, "--project"),
        tag: Optional[list[str]] = typer.Option(None, "--tag", help="Tags (repeatable)"),
        defer: bool = typer.Option(
            False, "--defer", help="Persist captures immediately and process later"
        ),
        live: bool = typer.Option(
            False,
            "--live",
            help="Query Apple Mail directly instead of using the local mail index.",
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        try:
            if live:
                result = service.find_flagged_mail(
                    days=days,
                    account=account,
                    mailbox=mailbox,
                    limit=limit,
                )
            else:
                _require_mail_index(service)
                result = service.find_flagged_mail_local_index(
                    days=days,
                    account=account,
                    mailbox=mailbox,
                    limit=limit,
                )
        except AppleProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = [
            _ingest_capture(
                capture_from_apple_mail(message, tags=tag, project=project),
                defer=defer,
            )
            for message in result.messages
        ]
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not payload:
            console.print("[dim]No flagged messages matched the selection.[/dim]")
            return
        console.print(f"[bold]Ingested:[/bold] {len(payload)} flagged mail capture(s)")
        for item in payload:
            console.print(
                f"- {item.get('capture_id')} | {item.get('status')} | {item.get('vault_path') or '-'}"  # noqa: E501
            )

    calendar_app = typer.Typer(help="Local Apple Calendar operations.")
    apple_app.add_typer(calendar_app, name="calendar")

    @calendar_app.command("next")
    def apple_calendar_next(
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        try:
            event = service.get_next_meeting()
        except AppleProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = event.model_dump(mode="json") if event is not None else {}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not event:
            console.print("[dim]No upcoming meeting found.[/dim]")
            return
        console.print(f"[bold]{event.title}[/bold] {_format_display_datetime(event.start_at)}")
        if event.location:
            console.print(f"Location: {event.location}")
        if event.attendees:
            console.print(
                "Attendees: "
                + ", ".join(a.person.email or a.person.display_name or "" for a in event.attendees)
            )

    @calendar_app.command("upcoming")
    def apple_calendar_upcoming(
        start: Optional[str] = typer.Option(None, "--start", help="ISO date/time"),
        end: Optional[str] = typer.Option(None, "--end", help="ISO date/time"),
        calendar: list[str] = typer.Option(
            None, "--calendar", help="Calendar name filter; repeat for multiple"
        ),
        limit: int = typer.Option(20, "--limit", min=1, max=200),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        try:
            result = service.list_upcoming_events(
                start=_parse_iso(start),
                end=_parse_iso(end),
                calendar_names=calendar or None,
                limit=limit,
            )
        except AppleProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = result.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not result.events:
            console.print("[dim]No upcoming events found.[/dim]")
            return
        for item in result.events:
            console.print(
                f"- {item.title} | {_format_display_datetime(item.start_at)} | {item.calendar_name or '-'}"  # noqa: E501
            )

    @calendar_app.command("get")
    def apple_calendar_get(
        identifier: str = typer.Argument(..., help="Event id or stable local reference"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        try:
            event = service.get_event(identifier)
        except AppleProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = event.model_dump(mode="json") if event is not None else {}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not event:
            console.print("[dim]Event not found.[/dim]")
            return
        console.print(f"[bold]{event.title}[/bold] {_format_display_datetime(event.start_at)}")
        console.print(f"Calendar: {event.calendar_name or '-'}")
        if event.location:
            console.print(f"Location: {event.location}")

    @calendar_app.command("attendees")
    def apple_calendar_attendees(
        identifier: str = typer.Argument(..., help="Event id or stable local reference"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        try:
            attendees = service.get_event_attendees(identifier)
        except AppleProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(attendees, indent=2))
            return
        if not attendees:
            console.print("[dim]No attendees found.[/dim]")
            return
        for attendee in attendees:
            console.print(f"- {attendee}")

    @calendar_app.command("ingest-next")
    def apple_calendar_ingest_next(
        project: Optional[str] = typer.Option(None, "--project"),
        tag: Optional[list[str]] = typer.Option(None, "--tag", help="Tags (repeatable)"),
        defer: bool = typer.Option(
            False, "--defer", help="Persist capture immediately and process later"
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        try:
            event = service.get_next_meeting()
        except AppleProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        if event is None:
            console.print("[dim]No upcoming meeting found.[/dim]")
            raise typer.Exit(1)
        capture = capture_from_apple_calendar_event(event, tags=tag, project=project)
        _emit_ingest_result(_ingest_capture(capture, defer=defer), json_out=json_out)

    reminders_app = typer.Typer(help="Local Apple Reminders operations.")
    apple_app.add_typer(reminders_app, name="reminders")

    @reminders_app.command("list")
    def apple_reminders_list(
        reminder_list: list[str] = typer.Option(
            None, "--list", help="Reminder list name filter; repeat for multiple"
        ),
        due_before: Optional[str] = typer.Option(None, "--due-before", help="ISO date/time"),
        limit: int = typer.Option(20, "--limit", min=1, max=200),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        try:
            reminders = service.list_open_reminders(
                list_names=reminder_list or None,
                due_before=_parse_iso(due_before),
                limit=limit,
            )
        except AppleProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = [item.model_dump(mode="json") for item in reminders]
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not reminders:
            console.print("[dim]No open reminders found.[/dim]")
            return
        for item in reminders:
            console.print(
                f"- {item.title} | {item.list_name or '-'} | {_format_display_datetime(item.due_at)}"  # noqa: E501
            )

    @reminders_app.command("completed")
    def apple_reminders_completed(
        reminder_list: list[str] = typer.Option(
            None, "--list", help="Reminder list name filter; repeat for multiple"
        ),
        limit: int = typer.Option(20, "--limit", min=1, max=200),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        try:
            reminders = service.list_recently_completed_reminders(
                list_names=reminder_list or None,
                limit=limit,
            )
        except AppleProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = [item.model_dump(mode="json") for item in reminders]
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not reminders:
            console.print("[dim]No completed reminders found.[/dim]")
            return
        for item in reminders:
            console.print(
                f"- {item.title} | {item.list_name or '-'} | {_format_display_datetime(item.completed_at)}"  # noqa: E501
            )

    @reminders_app.command("get")
    def apple_reminders_get(
        identifier: str = typer.Argument(..., help="Reminder id or stable local reference"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        try:
            reminder = service.get_reminder(identifier)
        except AppleProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = reminder.model_dump(mode="json") if reminder is not None else {}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not reminder:
            console.print("[dim]Reminder not found.[/dim]")
            return
        console.print(f"[bold]{reminder.title}[/bold]")
        console.print(f"List: {reminder.list_name or '-'}")
        console.print(f"Due: {_format_display_datetime(reminder.due_at)}")
        console.print(f"Completed: {'yes' if reminder.completed else 'no'}")
        if reminder.notes:
            console.print(reminder.notes)

    @reminders_app.command("ingest")
    def apple_reminders_ingest(
        identifier: str = typer.Argument(..., help="Reminder id or stable local reference"),
        project: Optional[str] = typer.Option(None, "--project"),
        tag: Optional[list[str]] = typer.Option(None, "--tag", help="Tags (repeatable)"),
        defer: bool = typer.Option(
            False, "--defer", help="Persist capture immediately and process later"
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        try:
            reminder = service.get_reminder(identifier)
        except AppleProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        if reminder is None:
            console.print("[dim]Reminder not found.[/dim]")
            raise typer.Exit(1)
        capture = capture_from_apple_reminder(reminder, tags=tag, project=project)
        _emit_ingest_result(_ingest_capture(capture, defer=defer), json_out=json_out)

    workflow_app = typer.Typer(help="Cross-workflow Apple helpers.")
    apple_app.add_typer(workflow_app, name="workflow")

    index_app = typer.Typer(help="Optional local Apple mail index operations.")
    apple_app.add_typer(index_app, name="index")

    @workflow_app.command("next-meeting-unread-mail")
    def apple_workflow_next_meeting_unread_mail(
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        try:
            bundle = service.get_next_meeting_and_related_unread_emails()
        except AppleProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = bundle.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(payload.get("summary") or "")
        for item in bundle.unread_messages:
            sender = item.sender.email or item.sender.display_name or ""
            console.print(
                f"- {item.subject} | {sender} | {_format_display_datetime(item.received_at)}"
            )

    @workflow_app.command("day-summary")
    def apple_workflow_day_summary(
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        try:
            summary = service.summarize_upcoming_day_with_actionable_mail()
        except AppleProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = summary.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(payload.get("summary") or "")
        for item in summary.events:
            console.print(f"- {item.title} | {_format_display_datetime(item.start_at)}")

    @workflow_app.command("recent-attendee-mail")
    def apple_workflow_recent_attendee_mail(
        days: int = typer.Option(14, "--days", min=1, max=365),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        try:
            messages = service.find_recent_mail_from_calendar_attendees(days=days)
        except AppleProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = [item.model_dump(mode="json") for item in messages]
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not messages:
            console.print("[dim]No recent attendee mail found.[/dim]")
            return
        for item in messages:
            sender = item.sender.email or item.sender.display_name or ""
            console.print(
                f"- {item.subject} | {sender} | {_format_display_datetime(item.received_at)}"
            )

    @workflow_app.command("ingest-next-meeting-context")
    def apple_workflow_ingest_next_meeting_context(
        project: Optional[str] = typer.Option(None, "--project"),
        tag: Optional[list[str]] = typer.Option(None, "--tag", help="Tags (repeatable)"),
        defer: bool = typer.Option(
            False, "--defer", help="Persist capture immediately and process later"
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        try:
            bundle = service.get_next_meeting_and_related_unread_emails()
        except AppleProviderError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        if bundle.event is None:
            console.print("[dim]No upcoming meeting found.[/dim]")
            raise typer.Exit(1)
        capture = capture_from_next_meeting_context(bundle, tags=tag, project=project)
        _emit_ingest_result(_ingest_capture(capture, defer=defer), json_out=json_out)

    @index_app.command("status")
    def apple_index_status(
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        payload = service.index_status()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[bold]enabled:[/bold] {payload.get('enabled')}  "
            f"[bold]messages:[/bold] {payload.get('total_messages')}  "
            f"[bold]last_indexed_at:[/bold] {_format_display_datetime(payload.get('last_indexed_at'))}"  # noqa: E501
        )

    @index_app.command("rebuild")
    def apple_index_rebuild(
        days: int = typer.Option(
            30, "--days", min=1, help="Only index messages received within this many days"
        ),
        account: Optional[str] = typer.Option(None, "--account"),
        mailbox: Optional[str] = typer.Option(None, "--mailbox"),
        limit_per_mailbox: int = typer.Option(200, "--limit-per-mailbox", min=1),
        timeout_seconds: Optional[int] = typer.Option(
            None,
            "--timeout-seconds",
            min=5,
            help="Per Apple Mail query timeout for index rebuild only.",
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        service = _get_cli_apple_service()
        try:
            payload = service.rebuild_local_mail_index(
                days=days,
                account=account,
                mailbox=mailbox,
                limit_per_mailbox=limit_per_mailbox,
                timeout_seconds=timeout_seconds,
            )
        except (AppleProviderError, RuntimeError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[green]indexed[/green] mailboxes={payload.get('mailbox_count')} "
            f"scanned={payload.get('scanned_messages')} upserted={payload.get('upserted_messages')}"
        )


def _parse_iso(value: str | None) -> datetime | None:
    return parse_user_datetime(value, get_settings())


def _ingest_capture(capture, *, defer: bool) -> dict[str, object]:
    settings = get_settings()
    store = get_capture_store()
    if defer:
        result = persist_capture(
            capture,
            capture_store=store,
            event_log=get_event_log(),
        )
    else:
        result = process_capture(
            capture,
            capture_store=store,
            vault_root=settings.paths.vault,
            event_log=get_event_log(),
            vector_store=get_vector_store(),
            entity_registry_path=settings.capture.entity_registry_path,
        )
    return {
        "capture_id": result.capture_id,
        "status": result.status.value,
        "note_id": result.note_id,
        "vault_path": result.vault_path,
        "related_note_ids": result.related_note_ids,
        "related_vault_paths": result.related_vault_paths,
        "error": result.error,
        "deferred": defer,
        "source_type": capture.source_type.value,
        "source_ref": capture.source_ref,
        "title_hint": capture.title_hint,
    }


def _emit_ingest_result(payload: dict[str, object], *, json_out: bool) -> None:
    if json_out:
        typer.echo(json.dumps(payload, indent=2))
        return
    status = str(payload.get("status") or "")
    style = "green" if status in {"normalized", "indexed"} else "yellow"
    console.print(
        f"[{style}]{status}[/{style}] {payload.get('capture_id')} "
        f"{payload.get('vault_path') or payload.get('error') or ''}".strip()
    )
