"""Commitment tracking commands."""

from __future__ import annotations

import json
from typing import Any, Optional

import typer
from rich.table import Table

from brain.cli._factory import _ensure_initialized, console
from brain.projects.followthrough import (
    conversation_commitments_ready_for_reminder,
    meeting_commitments_ready_for_reminder,
    queue_commitment_reminder,
)


def _open_status(status: str) -> bool:
    return status in {"open", "in_progress"}


def register(app: typer.Typer) -> None:
    commitments_app = typer.Typer(help="Durable commitments and follow-up tracking.")
    app.add_typer(commitments_app, name="commitments")

    @commitments_app.command("list")
    def commitments_list(
        status: Optional[str] = typer.Option(None, "--status", "-s", help="Filter by status"),
        project_id: Optional[str] = typer.Option(
            None, "--project-id", help="Filter by linked project id"
        ),
        limit: int = typer.Option(20, "--limit", min=1, help="Maximum commitments to show"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List commitments, newest first."""
        from brain.projects.store import ProjectStore

        settings = _ensure_initialized()
        store = ProjectStore(settings.paths.db_path)
        rows = store.list_commitments(status=status, project_id=project_id)[:limit]
        governed_summary = _commitment_action_summary_map()
        if json_out:
            typer.echo(json.dumps(rows, indent=2))
            return
        if not rows:
            console.print("[dim]No commitments found.[/dim]")
            return
        console.print("[bold]Latest Commitments[/bold]")
        for row in rows[:5]:
            due = f" due={row.get('due_date')}" if row.get("due_date") else ""
            owner = f" owner={row.get('owner')}" if row.get("owner") else ""
            console.print(f"  • {row.get('commitment_id')} {row.get('title')}{owner}{due}")
        table = Table(title=f"Commitments ({len(rows)})")
        table.add_column("Commitment ID", style="cyan")
        table.add_column("Title", style="white")
        table.add_column("Status", style="green")
        table.add_column("Owner", style="magenta")
        table.add_column("Due", style="yellow")
        table.add_column("Governed", style="blue")
        table.add_column("Project", style="dim")
        for row in rows:
            table.add_row(
                str(row.get("commitment_id") or ""),
                str(row.get("title") or "")[:72],
                str(row.get("status") or ""),
                str(row.get("owner") or ""),
                str(row.get("due_date") or ""),
                governed_summary.get(str(row.get("commitment_id") or ""), ""),
                str(row.get("project_id") or ""),
            )
        console.print(table)

    @commitments_app.command("show")
    def commitments_show(
        commitment_id: str = typer.Argument(..., help="Commitment ID"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show one commitment."""
        from brain.projects.store import ProjectStore

        settings = _ensure_initialized()
        store = ProjectStore(settings.paths.db_path)
        record = store.get_commitment(commitment_id)
        if record is None:
            console.print(f"[red]Commitment not found:[/red] {commitment_id}")
            raise typer.Exit(1)
        payload = record.model_dump()
        payload["governed_actions"] = _linked_governed_actions(commitment_id)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[bold]{payload['title']}[/bold] ({payload['commitment_id']})")
        console.print(f"  Status: {payload['status']} | Priority: {payload['priority']}")
        if payload.get("owner"):
            console.print(f"  Owner: {payload['owner']}")
        if payload.get("due_date"):
            console.print(f"  Due: {payload['due_date']}")
        if payload.get("project_id"):
            console.print(f"  Project: {payload['project_id']}")
        if payload.get("task_id"):
            console.print(f"  Task: {payload['task_id']}")
        if payload.get("origin_type") or payload.get("origin_ref"):
            console.print(
                f"  Origin: {payload.get('origin_type') or '-'} {payload.get('origin_ref') or ''}"
            )
        reminder_state = (payload.get("metadata") or {}).get("reminder_state")
        if reminder_state:
            console.print(f"  Reminder state: {reminder_state}")
        if payload.get("notes"):
            console.print(f"  Notes: {payload['notes']}")
        if payload["governed_actions"]:
            console.print("  Governed actions:")
            for row in payload["governed_actions"][:5]:
                console.print(
                    f"    - {row.get('action_id')} {row.get('action_type')} "
                    f"status={row.get('status')} approval={row.get('approval_status')}"
                )

    @commitments_app.command("done")
    def commitments_done(
        commitment_id: str = typer.Argument(..., help="Commitment ID"),
    ) -> None:
        """Mark a commitment done."""
        _set_commitment_status(commitment_id=commitment_id, status="done")

    @commitments_app.command("update")
    def commitments_update(
        commitment_id: str = typer.Argument(..., help="Commitment ID"),
        status: str = typer.Option(
            ...,
            "--status",
            help="New status: open|in_progress|done|dropped",
        ),
    ) -> None:
        """Update commitment status."""
        _set_commitment_status(commitment_id=commitment_id, status=status)

    @commitments_app.command("remind")
    def commitments_remind(
        commitment_id: str = typer.Argument(..., help="Commitment ID"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Queue a governed reminder action for one commitment."""
        from brain.projects.store import ProjectStore

        settings = _ensure_initialized()
        store = ProjectStore(settings.paths.db_path)
        commitment = store.get_commitment(commitment_id)
        if commitment is None:
            console.print(f"[red]Commitment not found:[/red] {commitment_id}")
            raise typer.Exit(1)
        try:
            action = queue_commitment_reminder(
                commitment_id=commitment.commitment_id,
                settings=settings,
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        payload = {
            "commitment_id": commitment.commitment_id,
            "action_id": action.action_id,
            "status": action.status,
            "approval_status": action.approval_status,
            "target": action.target,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[green]Queued commitment reminder:[/green] {action.action_id} for {commitment.commitment_id}"  # noqa: E501
        )
        console.print("[dim]Approve with:[/dim] sb actions approve " + action.action_id)

    @commitments_app.command("remind-conversations")
    def commitments_remind_conversations(
        days_ahead: int = typer.Option(
            2,
            "--days-ahead",
            min=0,
            help="Queue reminders for conversation-origin commitments due within this many days.",
        ),
        limit: int = typer.Option(20, "--limit", min=1, help="Maximum commitments to consider"),
        dry_run: bool = typer.Option(
            False,
            "--dry-run",
            help="Preview eligible commitments without queueing reminder actions.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Queue governed reminder actions for promoted email promises nearing due date."""
        settings = _ensure_initialized()
        candidates = conversation_commitments_ready_for_reminder(
            settings=settings,
            days_ahead=days_ahead,
            limit=limit,
        )
        queued: list[dict[str, Any]] = []
        for row in candidates:
            if dry_run:
                queued.append(
                    {
                        "commitment_id": row["commitment_id"],
                        "title": row["title"],
                        "owner": row["owner"],
                        "due_date": row["due_date"],
                        "why": row["why"],
                        "status": "eligible",
                    }
                )
                continue
            action = queue_commitment_reminder(
                commitment_id=row["commitment_id"],
                settings=settings,
            )
            queued.append(
                {
                    "commitment_id": row["commitment_id"],
                    "title": row["title"],
                    "owner": row["owner"],
                    "due_date": row["due_date"],
                    "why": row["why"],
                    "status": "queued",
                    "action_id": action.action_id,
                }
            )

        payload = {
            "days_ahead": days_ahead,
            "dry_run": dry_run,
            "eligible_count": len(candidates),
            "queued_count": 0 if dry_run else len(queued),
            "items": queued,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not queued:
            console.print(
                "[dim]No promoted conversation commitments need reminders right now.[/dim]"
            )
            return
        heading = "Eligible" if dry_run else "Queued"
        console.print(
            f"[bold]{heading} conversation follow-through reminders:[/bold] {len(queued)}"
        )
        for row in queued[:10]:
            due = f" due={row['due_date']}" if row.get("due_date") else ""
            action = f" -> {row['action_id']}" if row.get("action_id") else ""
            console.print(
                f"  • {row['status']}: {row['title']}{due}{action} [dim]({row['why']})[/dim]"
            )

    @commitments_app.command("remind-meetings")
    def commitments_remind_meetings(
        days_ahead: int = typer.Option(
            2,
            "--days-ahead",
            min=0,
            help="Queue reminders for meeting-origin commitments due within this many days.",
        ),
        limit: int = typer.Option(20, "--limit", min=1, help="Maximum commitments to consider"),
        dry_run: bool = typer.Option(
            False,
            "--dry-run",
            help="Preview eligible commitments without queueing reminder actions.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Queue governed reminder actions for due-soon meeting commitments."""
        settings = _ensure_initialized()
        candidates = meeting_commitments_ready_for_reminder(
            settings=settings,
            days_ahead=days_ahead,
            limit=limit,
        )
        queued: list[dict[str, Any]] = []
        for row in candidates:
            if dry_run:
                queued.append(
                    {
                        "commitment_id": row["commitment_id"],
                        "title": row["title"],
                        "owner": row["owner"],
                        "due_date": row["due_date"],
                        "why": row["why"],
                        "status": "eligible",
                    }
                )
                continue
            action = queue_commitment_reminder(
                commitment_id=row["commitment_id"],
                settings=settings,
            )
            queued.append(
                {
                    "commitment_id": row["commitment_id"],
                    "title": row["title"],
                    "owner": row["owner"],
                    "due_date": row["due_date"],
                    "why": row["why"],
                    "status": "queued",
                    "action_id": action.action_id,
                }
            )

        payload = {
            "days_ahead": days_ahead,
            "dry_run": dry_run,
            "eligible_count": len(candidates),
            "queued_count": 0 if dry_run else len(queued),
            "items": queued,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not queued:
            console.print("[dim]No meeting-origin commitments need reminders right now.[/dim]")
            return
        heading = "Eligible" if dry_run else "Queued"
        console.print(f"[bold]{heading} meeting follow-through reminders:[/bold] {len(queued)}")
        for row in queued[:10]:
            due = f" due={row['due_date']}" if row.get("due_date") else ""
            action = f" -> {row['action_id']}" if row.get("action_id") else ""
            console.print(
                f"  • {row['status']}: {row['title']}{due}{action} [dim]({row['why']})[/dim]"
            )


def _set_commitment_status(*, commitment_id: str, status: str) -> None:
    from brain.projects.store import ProjectStore

    if status not in {"open", "in_progress", "done", "dropped"}:
        console.print("[red]Invalid status.[/red] Use open, in_progress, done, or dropped.")
        raise typer.Exit(1)

    settings = _ensure_initialized()
    store = ProjectStore(settings.paths.db_path)
    record = store.get_commitment(commitment_id)
    if record is None:
        console.print(f"[red]Commitment not found:[/red] {commitment_id}")
        raise typer.Exit(1)

    if not store.update_commitment(commitment_id, status=status):
        console.print("[red]Unable to update commitment.[/red]")
        raise typer.Exit(1)

    state = "open" if _open_status(status) else status
    console.print(f"[green]Commitment marked {state}:[/green] {commitment_id}")


def _linked_governed_actions(commitment_id: str) -> list[dict[str, Any]]:
    from brain.actions import GovernedActionStore

    settings = _ensure_initialized()
    rows = GovernedActionStore(settings.paths.db_path).list_actions(limit=200)
    return [
        row
        for row in rows
        if str((row.get("metadata") or {}).get("commitment_id") or row.get("source_ref") or "")
        == commitment_id
    ]


def _latest_commitment_action(commitment_id: str) -> dict[str, Any] | None:
    rows = _linked_governed_actions(commitment_id)
    return rows[0] if rows else None


def _commitment_action_summary_map() -> dict[str, str]:
    return {
        commitment_id: _summarize_commitment_actions(rows)
        for commitment_id, rows in _linked_governed_actions_map().items()
    }


def _linked_governed_actions_map() -> dict[str, list[dict[str, Any]]]:
    from brain.actions import GovernedActionStore

    settings = _ensure_initialized()
    rows = GovernedActionStore(settings.paths.db_path).list_actions(limit=200)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        commitment_id = str(
            (row.get("metadata") or {}).get("commitment_id") or row.get("source_ref") or ""
        )
        if not commitment_id:
            continue
        grouped.setdefault(commitment_id, []).append(row)
    return grouped


def _summarize_commitment_actions(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return ""
    latest = rows[0]
    status = str(latest.get("status") or "")
    approval = str(latest.get("approval_status") or "")
    if status == "pending_approval" and approval == "pending":
        return "reminder_pending"
    if status == "executed" and approval == "approved":
        return "reminder_sent"
    if status == "denied" and approval == "denied":
        return "reminder_denied"
    return approval or status
