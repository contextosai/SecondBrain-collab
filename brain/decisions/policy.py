"""Decision policy catalog."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.state.db import get_connection
from brain.db.topology import StateDatabase, resolve_db_path


@dataclass
class DecisionPolicyRecord:
    policy_id: str
    strategy: str
    min_confidence: float = 0.0
    require_evidence: bool = True
    require_human_approval: bool = False
    metadata: dict[str, Any] | None = None
    version: int = 1
    status: str = "active"


class DecisionPolicyCatalog:
    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)

    def upsert(self, record: DecisionPolicyRecord) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO decision_policies (
                    policy_id, strategy, min_confidence, require_evidence,
                    require_human_approval, metadata_json, version, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(policy_id) DO UPDATE SET
                    strategy=excluded.strategy,
                    min_confidence=excluded.min_confidence,
                    require_evidence=excluded.require_evidence,
                    require_human_approval=excluded.require_human_approval,
                    metadata_json=excluded.metadata_json,
                    version=excluded.version,
                    status=excluded.status,
                    updated_at=excluded.updated_at
                """,
                (
                    record.policy_id,
                    record.strategy,
                    record.min_confidence,
                    1 if record.require_evidence else 0,
                    1 if record.require_human_approval else 0,
                    json.dumps(record.metadata or {}, ensure_ascii=True),
                    record.version,
                    record.status,
                    now,
                    now,
                ),
            )

    def list(self, status: str | None = "active") -> list[dict[str, Any]]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            if status is None:
                rows = conn.execute(
                    "SELECT * FROM decision_policies ORDER BY updated_at DESC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM decision_policies WHERE status = ? ORDER BY updated_at DESC",
                    (status,),
                ).fetchall()
            return [dict(r) for r in rows]
