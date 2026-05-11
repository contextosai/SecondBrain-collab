"""Semantic ID registry and lineage persistence."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, domain_migrations_dir, resolve_db_path
from brain.state.db import get_connection


@dataclass
class RegistryRecord:
    semantic_id: str
    internal_type: str
    internal_id: str
    version: int = 1
    metadata: dict[str, Any] | None = None


class EntityRegistry:
    """Maps semantic IDs to internal IDs and tracks versions."""

    def __init__(self, db_path: Path):
        resolved = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
        run_migrations(
            resolved,
            migrations_dir=domain_migrations_dir(StateDatabase.KNOWLEDGE),
        )
        self.db_path = resolved

    def upsert(self, record: RegistryRecord) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO entity_registry (
                    semantic_id, internal_type, internal_id, version,
                    metadata_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(semantic_id) DO UPDATE SET
                    internal_type=excluded.internal_type,
                    internal_id=excluded.internal_id,
                    version=excluded.version,
                    metadata_json=excluded.metadata_json,
                    updated_at=excluded.updated_at
                """,
                (
                    record.semantic_id,
                    record.internal_type,
                    record.internal_id,
                    record.version,
                    json.dumps(record.metadata or {}, ensure_ascii=True),
                    now,
                    now,
                ),
            )

    def get(self, semantic_id: str) -> dict[str, Any] | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM entity_registry WHERE semantic_id = ?",
                (semantic_id,),
            ).fetchone()
            return dict(row) if row else None

    def find_internal(self, internal_type: str, internal_id: str) -> list[dict[str, Any]]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT * FROM entity_registry
                WHERE internal_type = ? AND internal_id = ?
                ORDER BY version DESC
                """,
                (internal_type, internal_id),
            ).fetchall()
            return [dict(r) for r in rows]


class LineageStore:
    """Stores derived-from and related lineage links between semantic IDs."""

    def __init__(self, db_path: Path):
        resolved = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
        run_migrations(
            resolved,
            migrations_dir=domain_migrations_dir(StateDatabase.KNOWLEDGE),
        )
        self.db_path = resolved

    def link(
        self,
        from_semantic_id: str,
        to_semantic_id: str,
        relation_type: str,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        link_id = f"lnk_{uuid4().hex[:16]}"
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO lineage_links (
                    link_id, from_semantic_id, to_semantic_id,
                    relation_type, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    link_id,
                    from_semantic_id,
                    to_semantic_id,
                    relation_type,
                    json.dumps(metadata or {}, ensure_ascii=True),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
        return link_id

    def neighbors(self, semantic_id: str, limit: int = 100) -> list[dict[str, Any]]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT * FROM lineage_links
                WHERE from_semantic_id = ? OR to_semantic_id = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (semantic_id, semantic_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]
