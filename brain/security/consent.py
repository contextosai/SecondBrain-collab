"""Consent registry for sensitive operation scopes."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.state.db import get_connection
from brain.db.topology import StateDatabase, resolve_db_path


class ConsentStore:
    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)

    def set_consent(
        self,
        subject_id: str,
        scope: str,
        granted: bool,
        *,
        source: str = "cli",
        expires_at: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        now = datetime.now(timezone.utc).isoformat()
        consent_id = f"cns_{uuid4().hex[:16]}"
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO consent_records (
                    consent_id, subject_id, scope, granted, source,
                    expires_at, metadata_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    consent_id,
                    subject_id,
                    scope,
                    1 if granted else 0,
                    source,
                    expires_at,
                    json.dumps(metadata or {}, ensure_ascii=True),
                    now,
                    now,
                ),
            )
        return consent_id

    def has_grant(self, subject_id: str, scope: str) -> bool:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT granted, expires_at FROM consent_records
                WHERE subject_id = ? AND scope = ?
                ORDER BY updated_at DESC LIMIT 1
                """,
                (subject_id, scope),
            ).fetchone()
            if not row:
                return False
            if not bool(row["granted"]):
                return False
            expires = row["expires_at"]
            if not expires:
                return True
            return expires > datetime.now(timezone.utc).isoformat()

    def list_subject(self, subject_id: str) -> list[dict[str, Any]]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT * FROM consent_records
                WHERE subject_id = ?
                ORDER BY updated_at DESC
                """,
                (subject_id,),
            ).fetchall()
            return [dict(r) for r in rows]
