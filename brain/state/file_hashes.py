from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path
from typing import Any

from brain.db import run_migrations
from brain.db.connection import get_connection
from datetime import datetime, timezone


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()

class FileHashStore:
    """Tracks file content hashes for incremental ingest gating."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        run_migrations(self.db_path)

    @staticmethod
    def compute_hash(path: Path | str) -> str:
        p = Path(path)
        h = hashlib.sha256()
        h.update(p.read_bytes())
        return h.hexdigest()

    def needs_update(self, path: Path | str) -> tuple[bool, str]:
        """Return ``(needs_update, current_hash)``."""
        p = Path(path)
        current_hash = self.compute_hash(p)
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                "SELECT content_hash FROM file_hashes WHERE path = ? LIMIT 1",
                (str(p),),
            ).fetchone()
        if row is None or row[0] != current_hash:
            return True, current_hash
        return False, current_hash

    def record_ingest(self, path: Path | str, content_hash: str, chunk_count: int) -> None:
        p = Path(path)
        ts = _now()
        stat = p.stat() if p.exists() else None
        mtime = stat.st_mtime if stat else 0.0
        size = stat.st_size if stat else 0
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO file_hashes
                    (path, content_hash, mtime, size, chunk_count, last_ingest_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    content_hash   = excluded.content_hash,
                    mtime          = excluded.mtime,
                    size           = excluded.size,
                    chunk_count    = excluded.chunk_count,
                    last_ingest_at = excluded.last_ingest_at
                """,
                (str(p), content_hash, mtime, size, chunk_count, ts, ts),
            )

    def get_record(self, path: str) -> dict[str, Any] | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM file_hashes WHERE path = ? LIMIT 1", (path,)
            ).fetchone()
        return dict(row) if row else None

    def get_all_tracked_paths(self) -> list[str]:
        with get_connection(self.db_path) as conn:
            rows = conn.execute("SELECT path FROM file_hashes").fetchall()
        return [str(r[0]) for r in rows]

    def remove_path(self, path: str | Path) -> bool:
        with get_connection(self.db_path) as conn:
            cursor = conn.execute(
                "DELETE FROM file_hashes WHERE path = ?", (str(path),)
            )
        return (cursor.rowcount or 0) > 0

    def clear_all(self) -> int:
        with get_connection(self.db_path) as conn:
            cursor = conn.execute("DELETE FROM file_hashes")
        return cursor.rowcount or 0
