"""Cursor persistence for incremental connector sync."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


class ConnectorStateStore:
    """SQLite-backed cursor store keyed by connector + source.

    Tracks the last sync timestamp so connectors can request only
    items modified since the previous run.
    """

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        with sqlite3.connect(str(self.db_path)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS connector_cursors (
                    connector TEXT NOT NULL,
                    source_key TEXT NOT NULL,
                    cursor_value TEXT NOT NULL,
                    extra_json TEXT DEFAULT '{}',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (connector, source_key)
                )
                """
            )

    def get_cursor(self, connector: str, source_key: str) -> str | None:
        with sqlite3.connect(str(self.db_path)) as conn:
            row = conn.execute(
                "SELECT cursor_value FROM connector_cursors WHERE connector = ? AND source_key = ?",
                (connector, source_key),
            ).fetchone()
        return row[0] if row else None

    def set_cursor(
        self, connector: str, source_key: str, cursor_value: str, extra: dict | None = None
    ) -> None:
        with sqlite3.connect(str(self.db_path)) as conn:
            conn.execute(
                """
                INSERT INTO connector_cursors (connector, source_key, cursor_value, extra_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(connector, source_key)
                DO UPDATE SET cursor_value = excluded.cursor_value,
                              extra_json = excluded.extra_json,
                              updated_at = excluded.updated_at
                """,  # noqa: E501
                (
                    connector,
                    source_key,
                    cursor_value,
                    json.dumps(extra or {}),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def list_cursors(self, connector: str | None = None) -> list[dict]:
        with sqlite3.connect(str(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            if connector:
                rows = conn.execute(
                    "SELECT * FROM connector_cursors WHERE connector = ? ORDER BY updated_at DESC",
                    (connector,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM connector_cursors ORDER BY updated_at DESC"
                ).fetchall()
        return [dict(row) for row in rows]
