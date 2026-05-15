"""Persistence helpers for layered registry snapshots."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .db import get_connection
from .migrator import run_migrations
from .topology import StateDatabase, resolve_db_path


@dataclass(frozen=True)
class RegistrySnapshot:
    scope: str
    snapshot_name: str
    payload: dict[str, Any]
    source: str | None = None
    description: str | None = None
    created_at: str | None = None
    updated_at: str | None = None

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


class RegistrySnapshotStore:
    """Read/write registry snapshots from SQLite."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
        run_migrations(self.db_path)

    def get(self, *, scope: str, snapshot_name: str = "active") -> RegistrySnapshot | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT scope, snapshot_name, payload_json, source, description, created_at, updated_at
                FROM registry_snapshots
                WHERE scope = ? AND snapshot_name = ?
                LIMIT 1
                """,
                (scope, snapshot_name),
            ).fetchone()
        if row is None:
            return None
        return RegistrySnapshot(
            scope=row["scope"],
            snapshot_name=row["snapshot_name"],
            payload=_safe_json_object(row["payload_json"]),
            source=row["source"],
            description=row["description"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def set(
        self,
        *,
        scope: str,
        payload: dict[str, Any],
        snapshot_name: str = "active",
        source: str | None = "manual",
        description: str | None = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO registry_snapshots (
                    scope, snapshot_name, payload_json, source, description, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(scope, snapshot_name) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    source = excluded.source,
                    description = excluded.description,
                    updated_at = excluded.updated_at
                """,
                (
                    scope,
                    snapshot_name,
                    json.dumps(payload, ensure_ascii=True),
                    source,
                    description,
                    now,
                    now,
                ),
            )

    def list(
        self,
        *,
        scope: str | None = None,
        limit: int = 100,
    ) -> list[RegistrySnapshot]:
        query = """
            SELECT scope, snapshot_name, payload_json, source, description, created_at, updated_at
            FROM registry_snapshots
        """
        params: tuple[Any, ...] = ()
        if scope:
            query += " WHERE scope = ?"
            params = (scope,)
        query += " ORDER BY updated_at DESC, id DESC LIMIT ?"
        params = params + (max(1, int(limit)),)

        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(query, params).fetchall()

        out: list[RegistrySnapshot] = []
        for row in rows:
            out.append(
                RegistrySnapshot(
                    scope=row["scope"],
                    snapshot_name=row["snapshot_name"],
                    payload=_safe_json_object(row["payload_json"]),
                    source=row["source"],
                    description=row["description"],
                    created_at=row["created_at"],
                    updated_at=row["updated_at"],
                )
            )
        return out

    def promote(
        self,
        *,
        scope: str,
        from_snapshot: str,
        to_snapshot: str = "active",
        source: str | None = None,
        description: str | None = None,
    ) -> RegistrySnapshot:
        current = self.get(scope=scope, snapshot_name=from_snapshot)
        if current is None:
            raise ValueError(
                f"Registry snapshot not found for scope={scope} snapshot={from_snapshot}"
            )
        promoted_source = source or f"promoted:{from_snapshot}"
        self.set(
            scope=scope,
            snapshot_name=to_snapshot,
            payload=current.payload,
            source=promoted_source,
            description=description,
        )
        result = self.get(scope=scope, snapshot_name=to_snapshot)
        if result is None:
            raise RuntimeError("Failed to persist promoted registry snapshot.")
        return result


def _safe_json_object(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}
