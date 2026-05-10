"""Approval gate persistence and lookup utilities."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.state.db import get_connection
from brain.db.topology import StateDatabase, resolve_db_path


@dataclass(frozen=True)
class ApprovalRecord:
    approval_id: str
    subject_id: str
    gate_id: str
    decision: str
    approver: str | None
    rationale: str | None
    expires_at: str | None
    metadata_json: str | None
    created_at: str


class ApprovalStore:
    """Store and resolve approval gate decisions."""

    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)

    def record_decision(
        self,
        *,
        subject_id: str,
        gate_id: str,
        decision: str,
        approver: str | None = None,
        rationale: str | None = None,
        expires_at: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        approval_id = f"apr_{uuid4().hex[:16]}"
        now = datetime.now(timezone.utc).isoformat()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO approval_records (
                    approval_id, subject_id, gate_id, decision, approver,
                    rationale, expires_at, metadata_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    approval_id,
                    subject_id,
                    gate_id,
                    decision,
                    approver,
                    rationale,
                    expires_at,
                    json.dumps(metadata or {}, ensure_ascii=True),
                    now,
                ),
            )
        return approval_id

    def is_approved(self, subject_id: str, gate_id: str) -> bool:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT decision, expires_at
                FROM approval_records
                WHERE subject_id = ? AND gate_id = ?
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (subject_id, gate_id),
            ).fetchone()
            if not row:
                return False
            if str(row["decision"]).lower() != "approved":
                return False
            expires_at = row["expires_at"]
            if not expires_at:
                return True
            return expires_at > datetime.now(timezone.utc).isoformat()

    def list_subject(self, subject_id: str) -> list[dict[str, Any]]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT *
                FROM approval_records
                WHERE subject_id = ?
                ORDER BY created_at DESC
                """,
                (subject_id,),
            ).fetchall()
            return [dict(r) for r in rows]
