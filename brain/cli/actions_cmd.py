"""Governed action ledger commands."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer
from rich.table import Table

from brain.actions import (
    ActionStatus,
    ApprovalStatus,
    GovernedActionStore,
    is_terminal_status,
)
from brain.cli._factory import _ensure_initialized, console, get_a2a_bus, get_approval_store


def register(app: typer.Typer) -> None:
    actions_app = typer.Typer(help="Governed action ledger and approval controls.")
    app.add_typer(actions_app, name="actions")

    @actions_app.command("list")
    def actions_list(
        status: str | None = typer.Option(None, "--status", help="Filter by action status"),
        action_type: str | None = typer.Option(
            None, "--type", help="Filter by action type (for example a2a_publish)"
        ),
        approval_status: str | None = typer.Option(
            None, "--approval-status", help="Filter by approval status"
        ),
        limit: int = typer.Option(20, "--limit", min=1, help="Maximum actions to show"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List governed actions."""
        store = _action_store()
        rows = store.list_actions(
            status=status,
            action_type=action_type,
            approval_status=approval_status,
            limit=limit,
        )
        if json_out:
            typer.echo(json.dumps(rows, indent=2))
            return
        if not rows:
            console.print("[dim]No governed actions found.[/dim]")
            return
        table = Table(title=f"Governed Actions ({len(rows)})")
        table.add_column("Action ID", style="cyan")
        table.add_column("Type", style="blue")
        table.add_column("Title", style="white")
        table.add_column("Status", style="yellow")
        table.add_column("Approval", style="green")
        table.add_column("Target", style="magenta")
        for row in rows:
            table.add_row(
                str(row.get("action_id") or ""),
                str(row.get("action_type") or ""),
                str(row.get("title") or "")[:72],
                str(row.get("status") or ""),
                str(row.get("approval_status") or ""),
                str(row.get("target") or ""),
            )
        console.print(table)

    @actions_app.command("show")
    def actions_show(
        action_id: str = typer.Argument(..., help="Action ID"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show one governed action."""
        store = _action_store()
        record = store.get_action(action_id)
        if record is None:
            console.print(f"[red]Action not found:[/red] {action_id}")
            raise typer.Exit(1)
        payload = record.model_dump()
        payload["approvals"] = get_approval_store().list_subject(action_id)
        payload["draft_preview"] = _draft_preview_payload(record)
        payload["commitment_preview"] = _commitment_preview_payload(record)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[bold]{record.title}[/bold] ({record.action_id})")
        console.print(f"  Type: {record.action_type} | Status: {record.status}")
        console.print(
            f"  Approval: {record.approval_status}"
            + (f" [{record.approval_gate}]" if record.approval_gate else "")
        )
        if record.target:
            console.print(f"  Target: {record.target}")
        if record.source_type or record.source_ref:
            console.print(f"  Source: {record.source_type} {record.source_ref}".rstrip())
        if record.result_ref:
            console.print(f"  Result: {record.result_ref}")
        draft_preview = payload.get("draft_preview") or {}
        if draft_preview:
            console.print("\n[bold]Draft Preview[/bold]")
            if draft_preview.get("draft_id"):
                console.print(f"  Draft ID: {draft_preview['draft_id']}")
            if draft_preview.get("to"):
                console.print(f"  To: {draft_preview['to']}")
            if draft_preview.get("subject"):
                console.print(f"  Subject: {draft_preview['subject']}")
            if draft_preview.get("path"):
                console.print(f"  Path: {draft_preview['path']}")
            if draft_preview.get("body_preview"):
                console.print(f"  Preview: {draft_preview['body_preview']}")
        commitment_preview = payload.get("commitment_preview") or {}
        if commitment_preview:
            console.print("\n[bold]Linked Commitment[/bold]")
            console.print(
                f"  {commitment_preview.get('title') or commitment_preview.get('commitment_id')} "
                f"({commitment_preview.get('commitment_id')})"
            )
            if commitment_preview.get("status"):
                console.print(f"  Status: {commitment_preview['status']}")
            if commitment_preview.get("owner"):
                console.print(f"  Owner: {commitment_preview['owner']}")
            if commitment_preview.get("due_date"):
                console.print(f"  Due: {commitment_preview['due_date']}")
        if payload["approvals"]:
            console.print("\n[bold]Approvals[/bold]")
            for row in payload["approvals"]:
                console.print(
                    f"  • {row.get('decision')} gate={row.get('gate_id')} at {row.get('created_at')}"  # noqa: E501
                )

    @actions_app.command("approve")
    def actions_approve(
        action_id: str = typer.Argument(..., help="Action ID"),
        approver: str = typer.Option("user", "--approver", help="Approver label"),
        rationale: str = typer.Option("", "--why", help="Optional rationale"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Approve and execute a pending governed action when supported."""
        payload = _resolve_action(
            action_id=action_id, approved=True, approver=approver, rationale=rationale
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Approved action:[/green] {action_id} -> {payload['status']}")
        if payload.get("result_ref"):
            console.print(f"[dim]Result:[/dim] {payload['result_ref']}")

    @actions_app.command("deny")
    def actions_deny(
        action_id: str = typer.Argument(..., help="Action ID"),
        approver: str = typer.Option("user", "--approver", help="Approver label"),
        rationale: str = typer.Option("", "--why", help="Optional rationale"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Deny a pending governed action."""
        payload = _resolve_action(
            action_id=action_id, approved=False, approver=approver, rationale=rationale
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[yellow]Denied action:[/yellow] {action_id}")


def _action_store() -> GovernedActionStore:
    settings = _ensure_initialized()
    return GovernedActionStore(settings.paths.db_path)


def _resolve_action(
    *,
    action_id: str,
    approved: bool,
    approver: str,
    rationale: str,
) -> dict[str, str]:
    store = _action_store()
    record = store.get_action(action_id)
    if record is None:
        console.print(f"[red]Action not found:[/red] {action_id}")
        raise typer.Exit(1)
    if is_terminal_status(record.status) or record.approval_status in {
        ApprovalStatus.APPROVED.value,
        ApprovalStatus.DENIED.value,
    }:
        console.print(
            f"[yellow]Action already resolved:[/yellow] {action_id} "
            f"status={record.status} approval={record.approval_status}"
        )
        raise typer.Exit(1)

    gate_id = record.approval_gate or "human_review"
    approval_store = get_approval_store()

    if approved:
        approval_store.record_decision(
            subject_id=action_id,
            gate_id=gate_id,
            decision="approved",
            approver=approver,
            rationale=rationale or None,
            metadata={"action_type": record.action_type},
        )
        result_ref = record.result_ref
        try:
            if record.action_type == "a2a_publish":
                metadata = record.metadata or {}
                message_id = get_a2a_bus().publish(
                    from_agent=str(metadata.get("from_agent") or "actions_approve"),
                    to_agent=str(metadata.get("to_agent") or record.target),
                    task=str(metadata.get("task") or "meeting.followup"),
                    payload=dict(metadata.get("payload") or {}),
                    correlation_id=str(metadata.get("correlation_id") or "") or None,
                )
                result_ref = message_id
                store.approve_action(
                    action_id,
                    executed=True,
                    result_ref=message_id,
                    metadata_patch={"published_message_id": message_id},
                )
            elif record.action_type == "draft_send":
                message_id = _execute_draft_send(record)
                result_ref = message_id
                store.approve_action(
                    action_id,
                    executed=True,
                    result_ref=message_id,
                    metadata_patch={"sent_message_id": message_id, "draft_status": "sent"},
                )
            elif record.action_type == "commitment_reminder":
                message_id = _execute_commitment_reminder(record)
                result_ref = message_id
                store.approve_action(
                    action_id,
                    executed=True,
                    result_ref=message_id,
                    metadata_patch={"published_message_id": message_id},
                )
            else:
                store.approve_action(action_id)
        except Exception as exc:
            store.fail_action(
                action_id,
                error=str(exc),
                approval_status=ApprovalStatus.APPROVED.value,
                metadata_patch={"failed_action_type": record.action_type},
            )
            _sync_linked_commitment(
                record,
                action_id=action_id,
                outcome=ActionStatus.FAILED.value,
                result_ref="",
            )
            raise

        _sync_linked_commitment(
            record,
            action_id=action_id,
            outcome="executed" if approved else "denied",
            result_ref=result_ref or "",
        )

        refreshed = store.get_action(action_id)
        return {
            "action_id": action_id,
            "status": refreshed.status if refreshed else "approved",
            "approval_status": refreshed.approval_status if refreshed else "approved",
            "result_ref": result_ref or "",
        }

    approval_store.record_decision(
        subject_id=action_id,
        gate_id=gate_id,
        decision="denied",
        approver=approver,
        rationale=rationale or None,
        metadata={"action_type": record.action_type},
    )
    store.deny_action(action_id)
    _sync_linked_commitment(record, action_id=action_id, outcome="denied", result_ref="")
    refreshed = store.get_action(action_id)
    return {
        "action_id": action_id,
        "status": refreshed.status if refreshed else "denied",
        "approval_status": refreshed.approval_status if refreshed else "denied",
        "result_ref": refreshed.result_ref if refreshed and refreshed.result_ref else "",
    }


def _execute_draft_send(record) -> str:
    from brain.config import get_vault_dir
    from brain.connectors.gmail import GmailConnector
    from brain.drafts import DraftManager

    settings = _ensure_initialized()
    draft_id = str((record.metadata or {}).get("draft_id") or record.source_ref or "")
    if not draft_id:
        raise typer.Exit("draft_send action is missing draft_id metadata")

    manager = DraftManager(
        vault_root=get_vault_dir(),
        active_dir=settings.drafts.active_dir,
        sent_dir=settings.drafts.sent_dir,
        expired_dir=settings.drafts.expired_dir,
        expiry_days=settings.drafts.expiry_days,
    )
    draft = manager.get(draft_id)
    if draft is None:
        raise typer.Exit(f"Draft not found: {draft_id}")

    gmail = GmailConnector.from_settings(settings.connectors.gmail)
    result = gmail.send_message(to=draft.to, subject=draft.subject, body=draft.body)
    manager.mark_sent(draft_id)
    return str(result.get("id") or "")


def _execute_commitment_reminder(record) -> str:
    metadata = getattr(record, "metadata", {}) or {}
    to_agent = str(metadata.get("to_agent") or getattr(record, "target", "") or "")
    if not to_agent:
        raise typer.Exit("commitment_reminder action is missing target owner metadata")
    return str(
        get_a2a_bus().publish(
            from_agent=str(metadata.get("from_agent") or "commitments"),
            to_agent=to_agent,
            task=str(metadata.get("task") or "commitment.reminder"),
            payload=dict(metadata.get("payload") or {}),
            correlation_id=str(metadata.get("correlation_id") or "") or None,
        )
    )


def _sync_linked_commitment(record, *, action_id: str, outcome: str, result_ref: str) -> None:
    from brain.projects.store import ProjectStore

    commitment_id = str(
        (getattr(record, "metadata", {}) or {}).get("commitment_id")
        or getattr(record, "source_ref", "")
        or ""
    )
    if not commitment_id:
        return

    settings = _ensure_initialized()
    store = ProjectStore(settings.paths.db_path)
    commitment = store.get_commitment(commitment_id)
    if commitment is None:
        return

    metadata_patch: dict[str, Any] = {
        "last_governed_action_id": action_id,
        "last_governed_action_type": getattr(record, "action_type", ""),
        "last_governed_action_status": outcome,
        "last_governed_action_result_ref": result_ref,
    }
    status: str | None = None
    if getattr(record, "action_type", "") == "commitment_reminder":
        if outcome == "executed":
            metadata_patch["reminder_state"] = "sent"
            metadata_patch["last_reminded_via_action_id"] = action_id
            if commitment.status == "open":
                status = "in_progress"
        elif outcome == "denied":
            metadata_patch["reminder_state"] = "denied"
    store.update_commitment(commitment_id, status=status, metadata_patch=metadata_patch)


def _draft_preview_payload(record) -> dict[str, str]:
    if getattr(record, "action_type", "") != "draft_send":
        return {}

    metadata = getattr(record, "metadata", {}) or {}
    draft_id = str(metadata.get("draft_id") or getattr(record, "source_ref", "") or "")
    if not draft_id:
        return {}

    try:
        from brain.config import get_vault_dir
        from brain.drafts import DraftManager

        settings = _ensure_initialized()
        manager = DraftManager(
            vault_root=get_vault_dir(),
            active_dir=settings.drafts.active_dir,
            sent_dir=settings.drafts.sent_dir,
            expired_dir=settings.drafts.expired_dir,
            expiry_days=settings.drafts.expiry_days,
        )
        draft = manager.get(draft_id)
        if draft is not None:
            body_preview = " ".join(draft.body.split())
            return {
                "draft_id": draft.id,
                "to": draft.to,
                "subject": draft.subject,
                "path": str(draft.path) if draft.path else "",
                "body_preview": body_preview[:240],
            }
    except Exception:
        pass

    draft_path = str(metadata.get("draft_path") or getattr(record, "result_ref", "") or "")
    body_preview = ""
    if draft_path:
        try:
            text = Path(draft_path).read_text(encoding="utf-8")
            _, _, body = text.partition("\n---\n\n")
            body_preview = " ".join(body.split())[:240]
        except Exception:
            body_preview = ""

    return {
        "draft_id": draft_id,
        "to": str(metadata.get("draft_to") or getattr(record, "target", "") or ""),
        "subject": str(metadata.get("draft_subject") or ""),
        "path": draft_path,
        "body_preview": body_preview,
    }


def _commitment_preview_payload(record) -> dict[str, str]:
    metadata = getattr(record, "metadata", {}) or {}
    commitment_id = str(metadata.get("commitment_id") or getattr(record, "source_ref", "") or "")
    if not commitment_id:
        return {}

    try:
        from brain.projects.store import ProjectStore

        settings = _ensure_initialized()
        commitment = ProjectStore(settings.paths.db_path).get_commitment(commitment_id)
        if commitment is not None:
            return {
                "commitment_id": commitment.commitment_id,
                "title": commitment.title,
                "status": commitment.status,
                "owner": commitment.owner,
                "due_date": commitment.due_date or "",
            }
    except Exception:
        pass

    return {
        "commitment_id": commitment_id,
        "title": str(metadata.get("commitment_title") or ""),
        "status": "",
        "owner": str(metadata.get("owner") or getattr(record, "target", "") or ""),
        "due_date": str(metadata.get("due_date") or ""),
    }
