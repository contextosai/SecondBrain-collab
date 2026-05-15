"""File hash tracking for incremental ingest."""

import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .db import get_connection, get_write_queue
from .topology import StateDatabase, resolve_db_path


@dataclass
class FileRecord:
    """Record of a previously ingested file."""

    path: str
    content_hash: str
    mtime: float
    size: int
    chunk_count: int
    last_ingest_at: str


class FileHashStore:
    """Track file hashes for incremental ingest."""

    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)

    def _execute_write(self, sql: str, params: tuple = ()) -> int:
        result = get_write_queue(self.db_path).execute_sync(sql, params)
        return int(result or 0)

    @staticmethod
    def compute_hash(file_path: Path) -> str:
        """Compute SHA-256 hash of file content."""
        hasher = hashlib.sha256()
        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                hasher.update(chunk)
        return hasher.hexdigest()

    def get_record(self, path: str) -> Optional[FileRecord]:
        """Get the stored record for a file path."""
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT * FROM file_hashes WHERE path = ?", (path,)).fetchone()

            if row:
                return FileRecord(
                    path=row["path"],
                    content_hash=row["content_hash"],
                    mtime=row["mtime"],
                    size=row["size"],
                    chunk_count=row["chunk_count"],
                    last_ingest_at=row["last_ingest_at"],
                )
            return None

    def needs_update(self, file_path: Path) -> tuple[bool, str]:
        """
        Check if a file needs to be re-ingested.

        Returns (needs_update, content_hash).
        """
        path_str = str(file_path.resolve())
        stat = file_path.stat()

        record = self.get_record(path_str)
        if record is None:
            # New file, needs ingest
            content_hash = self.compute_hash(file_path)
            return True, content_hash

        # Check mtime first (fast path)
        if stat.st_mtime != record.mtime or stat.st_size != record.size:
            # File changed, check hash to be sure
            content_hash = self.compute_hash(file_path)
            if content_hash != record.content_hash:
                return True, content_hash
            # Same content despite different mtime/size, update mtime but skip ingest
            self._update_mtime(path_str, stat.st_mtime, stat.st_size)
            return False, content_hash

        # No change
        return False, record.content_hash

    def _update_mtime(self, path: str, mtime: float, size: int) -> None:
        """Update mtime without full re-ingest."""
        self._execute_write(
            "UPDATE file_hashes SET mtime = ?, size = ? WHERE path = ?",
            (mtime, size, path),
        )

    def record_ingest(self, file_path: Path, content_hash: str, chunk_count: int) -> None:
        """Record a successful ingest."""
        stat = file_path.stat()
        path_str = str(file_path.resolve())
        now = datetime.now(timezone.utc).isoformat()

        self._execute_write(
            """
            INSERT INTO file_hashes (path, content_hash, mtime, size, chunk_count, last_ingest_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(path) DO UPDATE SET
                content_hash = excluded.content_hash,
                mtime = excluded.mtime,
                size = excluded.size,
                chunk_count = excluded.chunk_count,
                last_ingest_at = excluded.last_ingest_at
            """,
            (path_str, content_hash, stat.st_mtime, stat.st_size, chunk_count, now),
        )

    def remove_path(self, path: str) -> bool:
        """Remove a path from tracking (use when file is deleted)."""
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                "SELECT 1 FROM file_hashes WHERE path = ? LIMIT 1", (path,)
            ).fetchone()
        if row is None:
            return False
        self._execute_write("DELETE FROM file_hashes WHERE path = ?", (path,))
        return True

    def clear_all(self) -> int:
        """Delete all file hash records. Returns count removed."""
        with get_connection(self.db_path) as conn:
            row = conn.execute("SELECT COUNT(*) FROM file_hashes").fetchone()
        count = int(row[0]) if row is not None else 0
        if count > 0:
            self._execute_write("DELETE FROM file_hashes")
        return count

    def get_all_tracked_paths(self) -> list[str]:
        """Get all tracked file paths."""
        with get_connection(self.db_path) as conn:
            rows = conn.execute("SELECT path FROM file_hashes").fetchall()
            return [row[0] for row in rows]

    def get_stats(self) -> dict:
        """Get statistics about tracked files."""
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) as file_count,
                    SUM(chunk_count) as total_chunks,
                    SUM(size) as total_size
                FROM file_hashes
                """
            ).fetchone()
            return {
                "file_count": row[0] or 0,
                "total_chunks": row[1] or 0,
                "total_size": row[2] or 0,
            }
