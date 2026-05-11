"""Durable approval memory for MCP capabilities."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.state.db import get_connection

from .models import (
    ApprovalConstraint,
    ApprovalMemoryRecord,
    ApprovalRequest,
    ApprovalResolution,
    ApprovalRevocationRecord,
    ApprovalScope,
    ApprovalSource,
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class MCPApprovalMemoryStore:
    """Persist and reuse MCP approvals with explicit scope and revocation."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)

    def remember(
        self,
        *,
        request: ApprovalRequest,
        resolution: ApprovalResolution,
        constraint: ApprovalConstraint,
        created_by: ApprovalSource = ApprovalSource.USER,
        expires_at: str | None = None,
    ) -> ApprovalMemoryRecord:
        memory_id = f"mcpam_{uuid4().hex[:16]}"
        now = utc_now_iso()
        metadata = {
            "trace_id": request.trace_id,
            "reason": resolution.reason,
        }
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO mcp_approval_memory (
                    memory_id, server_id, capability_name, decision, scope, session_id,
                    profile, workspace_id, transport, trust_tier, created_by, rationale,
                    side_effect_class, input_constraint_json, action_fingerprint, safety_fingerprint,
                    metadata_json, created_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,  # noqa: E501
                (
                    memory_id,
                    request.server_id,
                    request.capability_name,
                    "allow" if resolution.approved else "deny",
                    resolution.scope.value,
                    request.session_id,
                    constraint.profile,
                    constraint.workspace_id,
                    request.transport,
                    request.trust_tier,
                    created_by.value,
                    resolution.reason,
                    request.side_effect_class,
                    json.dumps(constraint.to_dict(), ensure_ascii=True),
                    constraint.action_fingerprint,
                    constraint.safety_fingerprint,
                    json.dumps(metadata, ensure_ascii=True),
                    now,
                    expires_at,
                ),
            )
        return ApprovalMemoryRecord(
            memory_id=memory_id,
            server_id=request.server_id,
            capability_name=request.capability_name,
            decision="allow" if resolution.approved else "deny",
            scope=resolution.scope,
            transport=request.transport,
            trust_tier=request.trust_tier,
            created_at=now,
            created_by=created_by,
            rationale=resolution.reason,
            expires_at=expires_at,
            profile=constraint.profile,
            workspace_id=constraint.workspace_id,
            session_id=request.session_id,
            side_effect_class=request.side_effect_class,
            input_constraint_summary=constraint.input_summary,
            action_fingerprint=constraint.action_fingerprint,
            safety_fingerprint=constraint.safety_fingerprint,
            metadata=metadata,
        )

    def match(
        self,
        *,
        request: ApprovalRequest,
        constraint: ApprovalConstraint,
    ) -> ApprovalMemoryRecord | None:
        records = self.list_records(active_only=True, server_id=request.server_id)
        ranked: list[tuple[int, ApprovalMemoryRecord]] = []
        for record in records:
            if not self._record_matches(record, request=request, constraint=constraint):
                continue
            ranked.append((self._priority(record.scope), record))
        if not ranked:
            return None
        ranked.sort(key=lambda item: (-item[0], item[1].created_at), reverse=False)
        record = ranked[0][1]
        self.mark_used(record.memory_id)
        return replace(record, use_count=record.use_count + 1, last_used_at=utc_now_iso())

    def revoke(self, memory_id: str, *, reason: str) -> ApprovalRevocationRecord | None:
        now = utc_now_iso()
        with get_connection(self.db_path) as conn:
            cursor = conn.execute(
                """
                UPDATE mcp_approval_memory
                SET revoked_at = ?, revoked_reason = ?
                WHERE memory_id = ? AND revoked_at IS NULL
                """,
                (now, reason, memory_id),
            )
            if int(cursor.rowcount or 0) <= 0:
                return None
        return ApprovalRevocationRecord(memory_id=memory_id, revoked_at=now, revoked_reason=reason)

    def explain(self, memory_id: str) -> ApprovalMemoryRecord | None:
        rows = self.list_records(active_only=False)
        for row in rows:
            if row.memory_id == memory_id:
                return row
        return None

    def mark_used(self, memory_id: str) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE mcp_approval_memory
                SET last_used_at = ?, use_count = use_count + 1
                WHERE memory_id = ?
                """,
                (utc_now_iso(), memory_id),
            )

    def list_records(
        self,
        *,
        active_only: bool = True,
        server_id: str | None = None,
        capability_name: str | None = None,
    ) -> list[ApprovalMemoryRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if active_only:
            clauses.append("revoked_at IS NULL")
            clauses.append("(expires_at IS NULL OR expires_at > ?)")
            params.append(utc_now_iso())
        if server_id:
            clauses.append("server_id = ?")
            params.append(server_id)
        if capability_name:
            clauses.append("capability_name = ?")
            params.append(capability_name)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with get_connection(self.db_path) as conn:
            conn.row_factory = None
            rows = conn.execute(
                f"""
                SELECT
                    memory_id, server_id, capability_name, decision, scope, session_id,
                    profile, workspace_id, transport, trust_tier, created_by, rationale,
                    side_effect_class, input_constraint_json, action_fingerprint, safety_fingerprint,
                    metadata_json, created_at, expires_at, revoked_at, revoked_reason, last_used_at, use_count
                FROM mcp_approval_memory
                {where}
                ORDER BY created_at DESC
                """,  # noqa: E501
                tuple(params),
            ).fetchall()
        records: list[ApprovalMemoryRecord] = []
        for row in rows:
            input_constraint = _load_json(row[13])
            metadata = _load_json(row[16])
            records.append(
                ApprovalMemoryRecord(
                    memory_id=str(row[0]),
                    server_id=str(row[1]),
                    capability_name=str(row[2] or ""),
                    decision=str(row[3]),
                    scope=ApprovalScope(str(row[4])),
                    session_id=str(row[5] or ""),
                    profile=str(row[6] or ""),
                    workspace_id=str(row[7] or ""),
                    transport=str(row[8] or ""),
                    trust_tier=str(row[9] or ""),
                    created_by=ApprovalSource(str(row[10] or ApprovalSource.USER.value)),
                    rationale=str(row[11] or ""),
                    side_effect_class=str(row[12] or ""),
                    input_constraint_summary=str(input_constraint.get("input_summary") or ""),
                    action_fingerprint=str(row[14] or ""),
                    safety_fingerprint=str(row[15] or ""),
                    metadata=metadata,
                    created_at=str(row[17]),
                    expires_at=str(row[18]) if row[18] else None,
                    revoked_at=str(row[19]) if row[19] else None,
                    revoked_reason=str(row[20] or ""),
                    last_used_at=str(row[21]) if row[21] else None,
                    use_count=int(row[22] or 0),
                )
            )
        return records

    @staticmethod
    def _priority(scope: ApprovalScope) -> int:
        return {
            ApprovalScope.CAPABILITY: 5,
            ApprovalScope.SERVER: 4,
            ApprovalScope.PROFILE: 3,
            ApprovalScope.WORKSPACE: 2,
            ApprovalScope.SESSION: 1,
        }.get(scope, 0)

    def _record_matches(
        self,
        record: ApprovalMemoryRecord,
        *,
        request: ApprovalRequest,
        constraint: ApprovalConstraint,
    ) -> bool:
        if record.transport != request.transport or record.trust_tier != request.trust_tier:
            return False
        if record.safety_fingerprint and record.safety_fingerprint != constraint.safety_fingerprint:
            return False
        if record.action_fingerprint and record.action_fingerprint != constraint.action_fingerprint:
            return False
        if record.scope == ApprovalScope.CAPABILITY:
            return record.capability_name == request.capability_name
        if record.scope == ApprovalScope.SERVER:
            return True
        if record.scope == ApprovalScope.PROFILE:
            return bool(record.profile) and record.profile == constraint.profile
        if record.scope == ApprovalScope.WORKSPACE:
            return bool(record.workspace_id) and record.workspace_id == constraint.workspace_id
        if record.scope == ApprovalScope.SESSION:
            return bool(record.session_id) and record.session_id == request.session_id
        return False


def _load_json(value: Any) -> dict[str, Any]:
    if not value:
        return {}
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(str(value))
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}
