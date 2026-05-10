"""Minimal SQLite connection helpers for migration and topology code."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any


class _ManagedConnection:
    """Wrap a SQLite connection so context-manager exit also closes it."""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)

    def __enter__(self) -> sqlite3.Connection:
        return self._conn

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        try:
            if exc_type is None:
                self._conn.commit()
            else:
                self._conn.rollback()
        finally:
            self._conn.close()


def get_connection(db_path: Path, wal_mode: bool = True) -> _ManagedConnection:
    """Return a managed SQLite connection with the repo's standard pragmas."""
    if str(db_path) != ":memory:":
        db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    if wal_mode:
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return _ManagedConnection(conn)
