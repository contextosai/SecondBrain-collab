from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from brain.db import run_migrations
from brain.db.connection import get_connection
from datetime import datetime, timezone


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class RegistrySnapshotStore:
    """Stores versioned registry snapshots in SQLite."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        run_migrations(self.db_path)

    def get(self, scope: str, snapshot_name: str = "active") -> SnapshotRecord | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT scope, snapshot_name, payload_json, source, description,
                       created_at, updated_at
                FROM registry_snapshots
                WHERE scope = ? AND snapshot_name = ?
                LIMIT 1
                """,
                (scope, snapshot_name),
            ).fetchone()
        if row is None:
            return None
        return SnapshotRecord(
            scope=str(row["scope"]),
            snapshot_name=str(row["snapshot_name"]),
            payload=json.loads(str(row["payload_json"])),
            source=row["source"],
            description=row["description"],
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def list(self, scope: str | None = None, limit: int = 100) -> list[SnapshotRecord]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            if scope is not None:
                rows = conn.execute(
                    """
                    SELECT scope, snapshot_name, payload_json, source, description,
                           created_at, updated_at
                    FROM registry_snapshots
                    WHERE scope = ?
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (scope, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT scope, snapshot_name, payload_json, source, description,
                           created_at, updated_at
                    FROM registry_snapshots
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        return [
            SnapshotRecord(
                scope=str(r["scope"]),
                snapshot_name=str(r["snapshot_name"]),
                payload=json.loads(str(r["payload_json"])),
                source=r["source"],
                description=r["description"],
                created_at=str(r["created_at"]),
                updated_at=str(r["updated_at"]),
            )
            for r in rows
        ]

    def set(
        self,
        scope: str,
        snapshot_name: str,
        payload: dict[str, Any],
        source: str | None = None,
        description: str | None = None,
    ) -> None:
        ts = _now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO registry_snapshots
                    (scope, snapshot_name, payload_json, source, description,
                     created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(scope, snapshot_name) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    source       = excluded.source,
                    description  = excluded.description,
                    updated_at   = excluded.updated_at
                """,
                (scope, snapshot_name, json.dumps(payload), source, description, ts, ts),
            )

    def delete(self, scope: str, snapshot_name: str | None = None) -> int:
        with get_connection(self.db_path) as conn:
            if snapshot_name is not None:
                cursor = conn.execute(
                    "DELETE FROM registry_snapshots WHERE scope = ? AND snapshot_name = ?",
                    (scope, snapshot_name),
                )
            else:
                cursor = conn.execute(
                    "DELETE FROM registry_snapshots WHERE scope = ?", (scope,)
                )
        return cursor.rowcount or 0


@dataclass
class SnapshotRecord:
    scope: str
    snapshot_name: str
    payload: dict[str, Any]
    source: str | None
    description: str | None
    created_at: str
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "scope": self.scope,
            "snapshot_name": self.snapshot_name,
            "payload": self.payload,
            "source": self.source,
            "description": self.description,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
