"""Full-text search over stored session items.

:class:`SessionSearchIndex` is an optional companion to
:class:`brain.kernel.session.SQLiteSession`. It maintains its own
SQLite FTS5 virtual table over ``(session_id, seq, role, content)``
so users (and the kernel) can search across long-lived conversation
history without scanning rows.

Wiring is deliberately decoupled from the session itself: callers
push items into the index after writing them to the session
(``add_item`` / ``add_items``). This keeps the kernel's session API
small and lets the index live in its own database file when desired
— useful when the session DB is on a slow network share but the
search index can stay local.

When the underlying SQLite build is missing FTS5 (rare on macOS /
Linux distro builds, common on stripped-down Windows builds) the
constructor raises :class:`FTS5Unavailable` so the caller can degrade
gracefully (e.g. skip indexing, fall back to LIKE-based search, surface
a one-time warning).

The connection is opened through
:func:`brain.kernel.sqlite_resilience.open_sqlite_with_wal_fallback`
so the index survives being placed on iCloud, SMB, NFS, and other
network filesystems.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from brain.kernel.sqlite_resilience import open_sqlite_with_wal_fallback

logger = logging.getLogger(__name__)


__all__ = [
    "FTS5Unavailable",
    "SearchHit",
    "SessionSearchIndex",
    "fts5_available",
]


class FTS5Unavailable(RuntimeError):
    """Raised when the active SQLite build does not expose FTS5."""


@dataclass(slots=True, frozen=True)
class SearchHit:
    """One result row from :meth:`SessionSearchIndex.search`."""

    session_id: str
    seq: int
    role: str
    content: str
    snippet: str
    rank: float


# ---------------------------------------------------------------------------
# Availability probe
# ---------------------------------------------------------------------------


def fts5_available(connection: sqlite3.Connection | None = None) -> bool:
    """Return True iff the SQLite build supports the FTS5 module.

    Optionally takes an existing connection; otherwise probes a fresh
    in-memory DB. Never raises.
    """

    conn = connection or sqlite3.connect(":memory:")
    try:
        try:
            conn.execute("CREATE VIRTUAL TABLE _fts5_probe USING fts5(x)")
            conn.execute("DROP TABLE _fts5_probe")
            return True
        except sqlite3.OperationalError:
            return False
    finally:
        if connection is None:
            conn.close()


# ---------------------------------------------------------------------------
# Query escaping
# ---------------------------------------------------------------------------


def _escape_fts5_query(query: str) -> str:
    """Escape *query* so user input can't break FTS5 syntax.

    FTS5 supports a rich query DSL (NEAR, OR, column filters, etc.) but
    most callers want plain word search. We quote each whitespace-
    separated token in double quotes — that disables operator parsing
    while preserving useful behaviour like multi-token search and
    Unicode tokenization. Stray double quotes in user input are
    stripped (they cannot be escaped inside an FTS5 phrase literal).
    """

    raw = (query or "").strip()
    if not raw:
        return ""
    tokens = [t.replace('"', "") for t in raw.split()]
    tokens = [t for t in tokens if t]
    if not tokens:
        return ""
    return " ".join(f'"{t}"' for t in tokens)


# ---------------------------------------------------------------------------
# Index
# ---------------------------------------------------------------------------


class SessionSearchIndex:
    """FTS5-backed search index over session items.

    Construct once at startup; reuse across requests. Thread-safe for
    add/remove/search via an internal write lock.

    Args:
        db_path: SQLite file to open (``":memory:"`` for ephemeral
            indexes — useful in tests). The parent directory is
            created if missing.
        table_name: FTS5 table name. Override if you keep multiple
            independent indexes in the same database.
    """

    def __init__(
        self,
        db_path: str | Path,
        *,
        table_name: str = "session_search",
    ) -> None:
        if not table_name.replace("_", "").isalnum():
            raise ValueError(f"table_name must be alphanumeric/underscore, got {table_name!r}")
        self._db_path = str(db_path)
        self._table = table_name
        self._write_lock = threading.Lock()

        result = open_sqlite_with_wal_fallback(self._db_path, check_same_thread=False)
        self._conn = result.connection
        self._journal_mode = result.journal_mode

        if not fts5_available(self._conn):
            self._conn.close()
            raise FTS5Unavailable("SQLite build does not include FTS5; session search disabled")

        self._ensure_schema()

    # ------------------------------------------------------------------
    # Schema
    # ------------------------------------------------------------------

    def _ensure_schema(self) -> None:
        # NB: FTS5 doesn't enforce types on its columns; we still
        # declare them for documentation and so PRAGMA table_info is
        # informative. The tokenizer default ('unicode61') handles
        # case-folding + diacritic stripping reasonably for most
        # languages. The UNINDEXED columns let us filter by session_id
        # and seq without spending tokenization budget on them.
        with self._write_lock:
            self._conn.execute(
                f"""
                CREATE VIRTUAL TABLE IF NOT EXISTS {self._table}
                USING fts5(
                    session_id UNINDEXED,
                    seq UNINDEXED,
                    role UNINDEXED,
                    content,
                    tokenize = 'unicode61'
                )
                """
            )
            self._conn.commit()

    # ------------------------------------------------------------------
    # Mutation
    # ------------------------------------------------------------------

    def add_item(
        self,
        session_id: str,
        seq: int,
        role: str,
        content: str,
    ) -> None:
        """Index a single session item."""

        if not content:
            return
        with self._write_lock:
            self._conn.execute(
                f"INSERT INTO {self._table}(session_id, seq, role, content) VALUES (?, ?, ?, ?)",
                (session_id, int(seq), role, content),
            )
            self._conn.commit()

    def add_items(
        self,
        session_id: str,
        items: Iterable[tuple[int, str, str]],
    ) -> int:
        """Bulk-index ``(seq, role, content)`` tuples for *session_id*.

        Returns the number of rows inserted (skipping empty content).
        """

        rows = [(session_id, int(seq), role, content) for seq, role, content in items if content]
        if not rows:
            return 0
        with self._write_lock:
            self._conn.executemany(
                f"INSERT INTO {self._table}(session_id, seq, role, content) VALUES (?, ?, ?, ?)",
                rows,
            )
            self._conn.commit()
        return len(rows)

    def remove_session(self, session_id: str) -> int:
        """Drop every indexed row for *session_id*. Returns rows deleted."""

        with self._write_lock:
            cur = self._conn.execute(
                f"DELETE FROM {self._table} WHERE session_id = ?",
                (session_id,),
            )
            deleted = cur.rowcount or 0
            self._conn.commit()
            return int(deleted)

    def clear(self) -> None:
        with self._write_lock:
            self._conn.execute(f"DELETE FROM {self._table}")
            self._conn.commit()

    # ------------------------------------------------------------------
    # Query
    # ------------------------------------------------------------------

    def search(
        self,
        query: str,
        *,
        limit: int = 20,
        session_id: str | None = None,
        snippet_chars: int = 64,
    ) -> list[SearchHit]:
        """Run an FTS5 search and return ranked :class:`SearchHit` rows.

        Empty / whitespace queries return ``[]``. The ``rank`` field
        is FTS5's negative-bm25 score (more negative = better match);
        rows are returned in best-first order.
        """

        match = _escape_fts5_query(query)
        if not match:
            return []
        limit = max(1, int(limit))

        params: list = [match]
        where_extra = ""
        if session_id is not None:
            where_extra = " AND session_id = ?"
            params.append(session_id)

        sql = (
            f"SELECT session_id, seq, role, content, "
            f"  snippet({self._table}, 3, '[[', ']]', '…', ?) AS snippet, "
            f"  bm25({self._table}) AS rank "
            f"FROM {self._table} WHERE {self._table} MATCH ?{where_extra} "
            f"ORDER BY rank ASC LIMIT ?"
        )
        params = (
            [int(snippet_chars), match] + ([session_id] if session_id is not None else []) + [limit]
        )
        cursor = self._conn.execute(sql, params)
        hits: list[SearchHit] = []
        for row in cursor.fetchall():
            hits.append(
                SearchHit(
                    session_id=str(row[0]),
                    seq=int(row[1]),
                    role=str(row[2]),
                    content=str(row[3]),
                    snippet=str(row[4]) if row[4] is not None else "",
                    rank=float(row[5]) if row[5] is not None else 0.0,
                )
            )
        return hits

    # ------------------------------------------------------------------
    # Housekeeping
    # ------------------------------------------------------------------

    def count(self, *, session_id: str | None = None) -> int:
        if session_id is None:
            row = self._conn.execute(f"SELECT count(*) FROM {self._table}").fetchone()
        else:
            row = self._conn.execute(
                f"SELECT count(*) FROM {self._table} WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        return int(row[0]) if row else 0

    def close(self) -> None:
        try:
            self._conn.close()
        except sqlite3.Error:
            pass

    def __enter__(self) -> "SessionSearchIndex":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()
