"""Ingest source registry — remembers root paths for automatic refresh."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, domain_migrations_dir, resolve_db_path
from brain.state.db import get_connection


@dataclass
class IngestSource:
    """A registered ingest source."""

    source_id: int
    root_path: str
    label: Optional[str]
    recursive: bool
    enabled: bool
    refresh_interval_minutes: int
    added_at: str
    last_refreshed_at: Optional[str]
    last_refresh_files: int
    last_refresh_chunks: int
    last_refresh_skipped: int
    last_refresh_errors: int

    @property
    def is_stale(self) -> bool:
        """True if the source hasn't been refreshed within its interval."""
        if self.last_refreshed_at is None:
            return True
        try:
            last = datetime.fromisoformat(self.last_refreshed_at)
            if last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
            age_minutes = (datetime.now(timezone.utc) - last).total_seconds() / 60
            return age_minutes >= self.refresh_interval_minutes
        except (ValueError, TypeError):
            return True


class IngestSourceStore:
    """Persistent registry of ingest source roots."""

    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
        run_migrations(
            self.db_path,
            migrations_dir=domain_migrations_dir(StateDatabase.KNOWLEDGE),
        )

    def _row_to_source(self, row: sqlite3.Row) -> IngestSource:
        return IngestSource(
            source_id=row["source_id"],
            root_path=row["root_path"],
            label=row["label"],
            recursive=bool(row["recursive"]),
            enabled=bool(row["enabled"]),
            refresh_interval_minutes=row["refresh_interval_minutes"],
            added_at=row["added_at"],
            last_refreshed_at=row["last_refreshed_at"],
            last_refresh_files=row["last_refresh_files"],
            last_refresh_chunks=row["last_refresh_chunks"],
            last_refresh_skipped=row["last_refresh_skipped"],
            last_refresh_errors=row["last_refresh_errors"],
        )

    def register(
        self,
        root_path: str | Path,
        *,
        label: Optional[str] = None,
        recursive: bool = True,
        refresh_interval_minutes: int = 30,
    ) -> IngestSource:
        """Register or update an ingest source. Returns the source record."""
        resolved = str(Path(root_path).resolve())
        now = datetime.now(timezone.utc).isoformat()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO ingest_sources (root_path, label, recursive, refresh_interval_minutes, added_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(root_path) DO UPDATE SET
                    label = COALESCE(excluded.label, ingest_sources.label),
                    recursive = excluded.recursive,
                    refresh_interval_minutes = excluded.refresh_interval_minutes
                """,  # noqa: E501
                (resolved, label, int(recursive), refresh_interval_minutes, now),
            )
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM ingest_sources WHERE root_path = ?", (resolved,)
            ).fetchone()
        return self._row_to_source(row)

    def record_refresh(
        self,
        root_path: str | Path,
        *,
        files: int,
        chunks: int,
        skipped: int,
        errors: int,
    ) -> None:
        """Record a completed refresh run for a source."""
        resolved = str(Path(root_path).resolve())
        now = datetime.now(timezone.utc).isoformat()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE ingest_sources SET
                    last_refreshed_at = ?,
                    last_refresh_files = ?,
                    last_refresh_chunks = ?,
                    last_refresh_skipped = ?,
                    last_refresh_errors = ?
                WHERE root_path = ?
                """,
                (now, files, chunks, skipped, errors, resolved),
            )

    def list_sources(self, *, enabled_only: bool = False) -> list[IngestSource]:
        """List all registered sources."""
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            sql = "SELECT * FROM ingest_sources"
            if enabled_only:
                sql += " WHERE enabled = 1"
            sql += " ORDER BY root_path"
            rows = conn.execute(sql).fetchall()
        return [self._row_to_source(r) for r in rows]

    def get_stale_sources(self) -> list[IngestSource]:
        """Return enabled sources that are overdue for refresh."""
        return [s for s in self.list_sources(enabled_only=True) if s.is_stale]

    def get_source(self, root_path: str | Path) -> Optional[IngestSource]:
        """Get a single source by root path."""
        resolved = str(Path(root_path).resolve())
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM ingest_sources WHERE root_path = ?", (resolved,)
            ).fetchone()
        return self._row_to_source(row) if row else None

    def set_enabled(self, root_path: str | Path, enabled: bool) -> bool:
        """Enable or disable a source. Returns True if found."""
        resolved = str(Path(root_path).resolve())
        with get_connection(self.db_path) as conn:
            cursor = conn.execute(
                "UPDATE ingest_sources SET enabled = ? WHERE root_path = ?",
                (int(enabled), resolved),
            )
        return cursor.rowcount > 0

    def remove(self, root_path: str | Path) -> bool:
        """Remove a source from the registry. Returns True if found."""
        resolved = str(Path(root_path).resolve())
        with get_connection(self.db_path) as conn:
            cursor = conn.execute("DELETE FROM ingest_sources WHERE root_path = ?", (resolved,))
        return cursor.rowcount > 0

    def set_interval(self, root_path: str | Path, minutes: int) -> bool:
        """Set the refresh interval for a source. Returns True if found."""
        resolved = str(Path(root_path).resolve())
        with get_connection(self.db_path) as conn:
            cursor = conn.execute(
                "UPDATE ingest_sources SET refresh_interval_minutes = ? WHERE root_path = ?",
                (minutes, resolved),
            )
        return cursor.rowcount > 0
