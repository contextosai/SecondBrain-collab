"""Cross-surface approval ledger commands."""

from __future__ import annotations

import json

import typer
from rich.table import Table

from brain.agent_runtime.policy import PermissionPolicy
from brain.cli._factory import _ensure_initialized, console
from brain.policies.command_safety import classify_command
from brain.runtime.contracts import ApprovalLedgerRecord


def _record_from_request(row: dict[str, object]) -> ApprovalLedgerRecord:
    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
    payload_dict = dict(payload) if isinstance(payload, dict) else {}
    argv = payload_dict.get("argv")
    command_text = " ".join(str(item) for item in argv) if isinstance(argv, list) else ""
    risk = classify_command(command_text) if command_text else None
    person_id = str(payload_dict.get("person_id") or "")
    actor = person_id or str(row.get("agent_id") or "")
    return ApprovalLedgerRecord(
        request_id=str(row.get("request_id") or ""),
        source_surface=str(
            payload_dict.get("source") or row.get("tool_name") or "approval_request"
        ),
        action_pattern=str(payload_dict.get("pattern") or ""),
        action_class=risk.level
        if risk is not None
        else str(payload_dict.get("action_class") or ""),
        actor=actor,
        decision=str(row.get("status") or ""),
        rationale=str(payload_dict.get("reason") or "") or None,
        session_id=str(row.get("session_id") or "") or None,
        trace_id=str(payload_dict.get("trace_id") or "") or None,
        created_at=str(row.get("created_at") or ""),
        resolved_at=str(row.get("resolved_at") or "") or None,
        metadata={
            "tool_name": row.get("tool_name"),
            "display": payload_dict.get("display"),
            "subject": payload_dict.get("subject"),
        },
    )


def register(app: typer.Typer) -> None:
    approvals_app = typer.Typer(help="Cross-surface approval audit ledger.")
    app.add_typer(approvals_app, name="approvals")

    @approvals_app.command("ledger")
    def approvals_ledger(
        status: str = typer.Option("", "--status", help="Filter approval request status"),
        limit: int = typer.Option(100, "--limit", min=1, max=1000, help="Rows to return"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show normalized approval records across chat, gateway, MCP, and sessions."""
        settings = _ensure_initialized()
        policy = PermissionPolicy(settings.paths.db_path, approval_mode="safe")
        rows = policy.list_requests(status=status or None, limit=limit)
        records = [_record_from_request(row).to_dict() for row in rows]
        payload = {"count": len(records), "approvals": records}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not records:
            console.print("[dim]No approval ledger records found.[/dim]")
            return
        table = Table(title="Approval Ledger")
        table.add_column("Request", style="cyan")
        table.add_column("Surface", style="white")
        table.add_column("Decision", style="green")
        table.add_column("Actor", style="magenta")
        table.add_column("Created", style="dim")
        for row in records:
            table.add_row(
                str(row.get("request_id") or ""),
                str(row.get("source_surface") or ""),
                str(row.get("decision") or ""),
                str(row.get("actor") or ""),
                str(row.get("created_at") or ""),
            )
        console.print(table)
