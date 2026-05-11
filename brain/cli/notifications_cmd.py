"""``sb notifications`` CLI — typed notification inbox."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

import typer

from brain.cli._factory import console
from brain.notifications.emit import notify_agent, notify_user
from brain.notifications.models import (
    NotificationRecipientType,
    NotificationSeverity,
)
from brain.notifications.store import NotificationStore


def register(app: typer.Typer) -> None:
    @app.command("list")
    def notif_list(
        recipient: Optional[str] = typer.Option(
            None, "--recipient", "-r", help="Filter by recipient type: user | agent"
        ),
        agent: Optional[str] = typer.Option(
            None, "--agent", help="Filter to a specific agent slug (implies --recipient agent)"
        ),
        unread: bool = typer.Option(False, "--unread", "-u", help="Only show unread notifications"),
        include_archived: bool = typer.Option(
            False, "--all", "-a", help="Include archived notifications"
        ),
        severity: Optional[str] = typer.Option(
            None,
            "--severity",
            "-s",
            help="Filter by severity: info | attention | action_required",
        ),
        type_filter: Optional[str] = typer.Option(
            None, "--type", "-t", help="Filter by event type (e.g. session.completed)"
        ),
        limit: int = typer.Option(50, "--limit", "-n", help="Max rows"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON"),
    ) -> None:
        """List notifications (defaults to unarchived across all recipients)."""
        store = NotificationStore()

        rt: NotificationRecipientType | None = None
        rid: str | None = None
        if agent:
            rt = NotificationRecipientType.AGENT
            rid = agent
        elif recipient:
            rt = NotificationRecipientType(recipient.lower())

        sev = NotificationSeverity(severity.lower()) if severity else None

        records = store.list(
            recipient_type=rt,
            recipient_id=rid,
            only_unread=unread,
            include_archived=include_archived,
            severity=sev,
            type=type_filter,
            limit=limit,
        )

        if json_out:
            typer.echo(json.dumps([n.model_dump(mode="json") for n in records]))
            return

        if not records:
            console.print("[dim]No notifications.[/dim]")
            return

        from rich.table import Table

        table = Table(show_header=True, header_style="bold")
        table.add_column("id", style="dim")
        table.add_column("when")
        table.add_column("recipient")
        table.add_column("severity")
        table.add_column("type")
        table.add_column("subject")
        table.add_column("flags")

        for n in records:
            when = _fmt_time(n.created_at)
            sev_colour = {
                NotificationSeverity.INFO: "",
                NotificationSeverity.ATTENTION: "yellow",
                NotificationSeverity.ACTION_REQUIRED: "red",
            }[n.severity]
            sev_cell = (
                f"[{sev_colour}]{n.severity.value}[/{sev_colour}]"
                if sev_colour
                else n.severity.value
            )
            recip = (
                n.recipient_type.value
                if not n.recipient_id
                else f"{n.recipient_type.value}:{n.recipient_id}"
            )
            flags = []
            if not n.read:
                flags.append("[bold]NEW[/bold]")
            if n.archived:
                flags.append("[dim]archived[/dim]")
            table.add_row(
                n.notification_id,
                when,
                recip,
                sev_cell,
                n.type,
                n.subject or "—",
                " ".join(flags) or "—",
            )

        console.print(table)
        counts = store.counts()
        console.print(
            f"\n[dim]unread={counts['unread']}  "
            f"action_required={counts['action_required']}  "
            f"archived={counts['archived']}  total={counts['total']}[/dim]"
        )

    @app.command("show")
    def notif_show(
        notification_id: str = typer.Argument(..., help="Notification id"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON"),
    ) -> None:
        """Show the full body of a single notification."""
        n = NotificationStore().get(notification_id)
        if n is None:
            console.print(f"[yellow]No notification: {notification_id}[/yellow]")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(n.model_dump(mode="json")))
            return
        console.print(f"[bold]{n.subject or n.type}[/bold]")
        console.print(
            f"[dim]{_fmt_time(n.created_at)}  severity={n.severity.value}  "
            f"type={n.type}  recipient={n.recipient_type.value}:{n.recipient_id or '(default)'}[/dim]\n"  # noqa: E501
        )
        if n.body:
            console.print(n.body)
        if n.subject_id:
            console.print(f"\n[dim]subject: {n.subject_type}/{n.subject_id}[/dim]")

    @app.command("read")
    def notif_read(
        notification_ids: list[str] = typer.Argument(..., help="One or more ids"),
        mark_all: bool = typer.Option(
            False,
            "--all",
            help="Mark ALL unread as read (ignores notification_ids).",
        ),
    ) -> None:
        """Mark notifications as read."""
        store = NotificationStore()
        if mark_all:
            n = store.mark_all_read()
            console.print(f"[green]Marked {n} notification(s) as read.[/green]")
            return
        updated = sum(1 for nid in notification_ids if store.mark_read(nid))
        console.print(f"[green]Marked {updated}/{len(notification_ids)} as read.[/green]")

    @app.command("archive")
    def notif_archive(
        notification_ids: list[str] = typer.Argument(..., help="One or more ids"),
    ) -> None:
        """Archive notifications (removes from default list views)."""
        store = NotificationStore()
        updated = sum(1 for nid in notification_ids if store.archive(nid))
        console.print(f"[green]Archived {updated}/{len(notification_ids)}.[/green]")

    @app.command("clear")
    def notif_clear(
        archived_only: bool = typer.Option(
            True,
            "--archived-only/--all",
            help="By default only archived are deleted. Pass --all to wipe everything.",
        ),
        yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation"),
    ) -> None:
        """Delete notifications permanently."""
        scope = "archived notifications" if archived_only else "ALL notifications"
        if not yes and not typer.confirm(f"Delete {scope}?"):
            raise typer.Exit(1)
        removed = NotificationStore().clear(only_archived=archived_only)
        console.print(f"[green]Deleted {removed}.[/green]")

    @app.command("emit")
    def notif_emit(
        type: str = typer.Argument(..., help="Event type (e.g. session.completed)"),
        subject: str = typer.Option("", "--subject", "-s", help="Short subject line"),
        body: str = typer.Option("", "--body", "-b", help="Longer detail body"),
        severity: str = typer.Option(
            "info",
            "--severity",
            help="info | attention | action_required",
        ),
        agent: Optional[str] = typer.Option(
            None, "--agent", help="Target agent slug (default: user)"
        ),
    ) -> None:
        """Emit a notification (handy for testing hooks)."""
        if agent:
            record = notify_agent(
                agent,
                type,
                subject=subject,
                body=body,
                severity=severity,
            )
        else:
            record = notify_user(
                type,
                subject=subject,
                body=body,
                severity=severity,
            )
        console.print(f"[green]{record.notification_id}[/green]  {type}")


def _fmt_time(iso: str) -> str:
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return iso[:16]
