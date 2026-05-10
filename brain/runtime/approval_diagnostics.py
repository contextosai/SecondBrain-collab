"""Approval audit diagnostics."""

from __future__ import annotations

from typing import Any

from brain.agent_runtime.policy import PermissionPolicy
from brain.policies.command_safety import classify_command
from brain.runtime.contracts import ApprovalLedgerRecord


def approval_ledger_record_from_request(row: dict[str, object]) -> ApprovalLedgerRecord:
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
        action_class=(
            risk.level if risk is not None else str(payload_dict.get("action_class") or "")
        ),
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


def approval_ledger_payload(
    approval_policy: PermissionPolicy,
    *,
    status: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    rows = approval_policy.list_requests(status=status or None, limit=limit)
    records = [approval_ledger_record_from_request(row).to_dict() for row in rows]
    return {"count": len(records), "approvals": records}
