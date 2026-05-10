"""SQLite store for per-page Notion sync state.

Tracks content hashes and projection versions alongside the existing
cursor-based ConnectorStateStore, enabling hash-based change detection
in addition to timestamp-based incremental sync.
"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class NotionSyncStore:
    """Per-page sync state: content hash, projection version, sync mode.

    Schema:
        notion_pages (
            page_id TEXT PRIMARY KEY,
            last_edited_time TEXT NOT NULL,
            content_hash TEXT NOT NULL DEFAULT '',
            projection_version INTEGER NOT NULL DEFAULT 0,
            sync_mode TEXT NOT NULL DEFAULT 'pull',
            updated_at TEXT NOT NULL
        )
    """

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS notion_pages (
                    page_id TEXT PRIMARY KEY,
                    last_edited_time TEXT NOT NULL,
                    content_hash TEXT NOT NULL DEFAULT '',
                    projection_version INTEGER NOT NULL DEFAULT 0,
                    sync_mode TEXT NOT NULL DEFAULT 'pull',
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_notion_pages_mode ON notion_pages(sync_mode)"
            )

    def get_record(self, page_id: str) -> dict[str, Any] | None:
        """Return the sync record for a page, or None if not tracked."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM notion_pages WHERE page_id = ?", (page_id,)
            ).fetchone()
        return dict(row) if row else None

    def upsert_record(
        self,
        page_id: str,
        last_edited_time: str,
        content_hash: str,
        *,
        sync_mode: str = "pull",
        projection_version: int = 0,
    ) -> None:
        """Insert or update the sync record for a page."""
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO notion_pages
                    (page_id, last_edited_time, content_hash, projection_version,
                     sync_mode, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(page_id) DO UPDATE SET
                    last_edited_time = excluded.last_edited_time,
                    content_hash = excluded.content_hash,
                    projection_version = excluded.projection_version,
                    sync_mode = excluded.sync_mode,
                    updated_at = excluded.updated_at
                """,
                (page_id, last_edited_time, content_hash, projection_version, sync_mode, now),
            )

    def list_records(self, *, sync_mode: str | None = None) -> list[dict[str, Any]]:
        """Return all tracked pages, optionally filtered by sync_mode."""
        with self._connect() as conn:
            if sync_mode:
                rows = conn.execute(
                    "SELECT * FROM notion_pages WHERE sync_mode = ? ORDER BY updated_at DESC",
                    (sync_mode,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM notion_pages ORDER BY updated_at DESC"
                ).fetchall()
        return [dict(r) for r in rows]

    def delete_record(self, page_id: str) -> None:
        """Remove tracking for a page."""
        with self._connect() as conn:
            conn.execute("DELETE FROM notion_pages WHERE page_id = ?", (page_id,))

    def is_changed(self, page_id: str, last_edited_time: str, content_hash: str) -> bool:
        """Return True if the page has changed since last tracked state."""
        record = self.get_record(page_id)
        if record is None:
            return True
        return (
            record["last_edited_time"] != last_edited_time or record["content_hash"] != content_hash
        )

    @staticmethod
    def hash_content(content: str) -> str:
        """SHA-256 hex digest of content string."""
        return hashlib.sha256(content.encode("utf-8")).hexdigest()
