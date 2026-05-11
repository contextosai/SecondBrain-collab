"""Governance overrides and operational controls for MCP."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.state.db import get_connection

from .models import GovernanceDecisionRecord


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class MCPGovernanceStore:
    """Persist operator overrides such as quarantine, pin, and ban."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)

    def set_override(
        self,
        *,
        target_type: str,
        target_id: str,
        action: str,
        rationale: str,
        value: dict[str, Any] | None = None,
        created_by: str = "operator",
    ) -> GovernanceDecisionRecord:
        record_id = f"mcpgov_{uuid4().hex[:16]}"
        now = utc_now_iso()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO mcp_governance_overrides (
                    override_id, target_type, target_id, action, value_json, rationale, created_at, created_by
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,  # noqa: E501
                (
                    record_id,
                    target_type,
                    target_id,
                    action,
                    json.dumps(value or {}, ensure_ascii=True),
                    rationale,
                    now,
                    created_by,
                ),
            )
        return GovernanceDecisionRecord(
            record_id=record_id,
            decision_type=target_type,
            target_id=target_id,
            action=action,
            rationale=rationale,
            created_at=now,
            metadata=value or {},
        )

    def revoke(self, record_id: str) -> GovernanceDecisionRecord | None:
        now = utc_now_iso()
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT target_type, target_id, action, rationale, value_json, created_at
                FROM mcp_governance_overrides
                WHERE override_id = ? AND revoked_at IS NULL
                """,
                (record_id,),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE mcp_governance_overrides SET revoked_at = ? WHERE override_id = ?",
                (now, record_id),
            )
        return GovernanceDecisionRecord(
            record_id=record_id,
            decision_type=str(row[0]),
            target_id=str(row[1]),
            action=str(row[2]),
            rationale=str(row[3] or ""),
            created_at=str(row[5]),
            revoked_at=now,
            metadata=_load_json(row[4]),
        )

    def list_active(
        self, *, target_type: str | None = None, action: str | None = None
    ) -> list[GovernanceDecisionRecord]:
        clauses = ["revoked_at IS NULL"]
        params: list[Any] = []
        if target_type:
            clauses.append("target_type = ?")
            params.append(target_type)
        if action:
            clauses.append("action = ?")
            params.append(action)
        with get_connection(self.db_path) as conn:
            rows = conn.execute(
                f"""
                SELECT override_id, target_type, target_id, action, rationale, created_at, revoked_at, value_json
                FROM mcp_governance_overrides
                WHERE {" AND ".join(clauses)}
                ORDER BY created_at DESC
                """,  # noqa: E501
                tuple(params),
            ).fetchall()
        return [
            GovernanceDecisionRecord(
                record_id=str(row[0]),
                decision_type=str(row[1]),
                target_id=str(row[2]),
                action=str(row[3]),
                rationale=str(row[4] or ""),
                created_at=str(row[5]),
                revoked_at=str(row[6]) if row[6] else None,
                metadata=_load_json(row[7]),
            )
            for row in rows
        ]

    def is_quarantined(self, server_id: str) -> bool:
        return any(
            row.target_id == server_id and row.action == "quarantine"
            for row in self.list_active(target_type="server", action="quarantine")
        )

    def pinned_capabilities(self) -> set[str]:
        return {row.target_id for row in self.list_active(target_type="capability", action="pin")}

    def banned_capabilities(self) -> set[str]:
        return {row.target_id for row in self.list_active(target_type="capability", action="ban")}


def _load_json(value: Any) -> dict[str, Any]:
    if not value:
        return {}
    try:
        parsed = json.loads(str(value))
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}
