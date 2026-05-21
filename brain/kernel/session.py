"""Lightweight conversation-session abstraction for the kernel.

A *session* persists the ordered list of messages exchanged with an
agent so subsequent runs can resume context without the caller having
to manage a separate history list. The contract is intentionally
minimal — four async methods — so anything from an in-memory dict to a
SQLite file to a remote durable store can satisfy it.

* :class:`SessionProtocol` — runtime-checkable Protocol; what most code
  should depend on.
* :class:`SessionBase` — ABC for first-party implementations; gives you
  ``session_id`` storage and a default ``__repr__``.
* :class:`InMemorySession` — dict-backed, ideal for tests.
* :class:`SQLiteSession` — single-file durable store, suitable for the
  CLI and local daemons.

A *message* is any JSON-serialisable mapping that contains at least a
``"role"``. The session does not interpret content; it just stores and
returns it in insertion order.

The optional ``limit`` argument to :meth:`get_items` returns the *most
recent* N items in chronological order, which is what context-window
trimming wants.

Seq-addressed extensions
========================

In addition to the minimal Protocol surface, the first-party
:class:`InMemorySession` and :class:`SQLiteSession` implementations also
support stable, monotonic per-session sequence numbers:

* :meth:`get_items_with_seq` — same items, paired with their seq.
* :meth:`replay_after` — items strictly after a known seq. Raises if
  that seq isn't actually in the session, because silently degrading to
  "replay everything" on a typo hides bugs.
* :meth:`fork` — branch the session at a checkpoint into a new
  ``session_id``. Validates the seq exists; rejects pre-existing
  destinations.

These are concrete methods on the first-party classes (not in the
Protocol) so external session implementations don't have to change. A
SQLite database written before this retrofit gets the ``seq`` column
added and backfilled on first open.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from abc import ABC, abstractmethod
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "InMemorySession",
    "SQLiteSession",
    "SessionBase",
    "SessionForkError",
    "SessionProtocol",
]


SessionItem = Mapping[str, Any]


class SessionForkError(RuntimeError):
    """Raised when a fork/replay operation cannot be completed safely.

    Single error type for everything that touches seq-addressed
    operations — replay-with-unknown-seq, fork-with-unknown-seq,
    fork-to-existing-destination. The message string carries the detail;
    we deliberately don't split into a hierarchy because every caller
    handles all three identically (surface the message, bail).
    """


@runtime_checkable
class SessionProtocol(Protocol):
    """The minimal interface a session must implement."""

    session_id: str

    async def get_items(self, limit: int | None = None) -> list[SessionItem]: ...

    async def add_items(self, items: list[SessionItem]) -> None: ...

    async def pop_item(self) -> SessionItem | None: ...

    async def clear_session(self) -> None: ...


class SessionBase(ABC):
    """ABC for in-tree session implementations."""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id

    @abstractmethod
    async def get_items(self, limit: int | None = None) -> list[SessionItem]: ...

    @abstractmethod
    async def add_items(self, items: list[SessionItem]) -> None: ...

    @abstractmethod
    async def pop_item(self) -> SessionItem | None: ...

    @abstractmethod
    async def clear_session(self) -> None: ...

    def __repr__(self) -> str:  # pragma: no cover - cosmetic
        return f"{type(self).__name__}(session_id={self.session_id!r})"


# ---------------------------------------------------------------------------
# In-memory implementation
# ---------------------------------------------------------------------------


class InMemorySession(SessionBase):
    """Dict-backed session; not durable, safe for tests.

    State is per-instance — two ``InMemorySession("sess-1")`` constructed
    in the same process do NOT share items, matching pre-retrofit
    behaviour that existing tests rely on.

    Fork still has to deliver items to a destination ``session_id`` that
    a different consumer can open. We do that through a class-level
    *fork-seed registry*: :meth:`fork` writes the forked items to
    ``InMemorySession._fork_seeds[dest_id]``, and a freshly-constructed
    ``InMemorySession(dest_id)`` picks them up exactly once. The seed is
    popped on first read, so a second open of the same destination
    starts empty (the seed has already been consumed). For durable
    cross-instance forks, use :class:`SQLiteSession`.
    """

    # Class-level "post-fork delivery" mailbox. Keyed by the destination
    # session_id. Cleared once a constructor consumes the seed.
    _fork_seeds: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    _fork_seeds_lock = threading.Lock()

    def __init__(self, session_id: str) -> None:
        super().__init__(session_id)
        # ``_items`` keeps the pre-retrofit ``list[dict]`` shape so
        # callers that side-load raw items via the private attribute
        # (e.g. tests exercising defensive-parse paths) keep working.
        # ``_seqs`` is the parallel seq column; ``_next_seq`` is the
        # monotonic counter (never reset by ``clear_session``, so forks
        # and replays don't reuse retired seqs in surprising ways
        # within a single session lifetime).
        self._items: list[dict[str, Any]] = []
        self._seqs: list[int] = []
        self._next_seq: int = 1
        with InMemorySession._fork_seeds_lock:
            seed = InMemorySession._fork_seeds.pop(session_id, None)
        if seed:
            for seq, it in seed:
                self._items.append(dict(it))
                self._seqs.append(seq)
            self._next_seq = self._seqs[-1] + 1
        self._lock = asyncio.Lock()

    def _seq_for(self, index: int) -> int | None:
        """Return the recorded seq for the item at ``_items[index]``.

        Returns ``None`` if no seq was recorded (which happens only when
        a caller side-loads ``_items`` directly). Used by the seq-aware
        accessors to skip those side-loaded rows.
        """
        return self._seqs[index] if index < len(self._seqs) else None

    async def get_items(self, limit: int | None = None) -> list[SessionItem]:
        async with self._lock:
            if limit is None or limit >= len(self._items):
                return list(self._items)
            if limit <= 0:
                return []
            return list(self._items[-limit:])

    async def add_items(self, items: list[SessionItem]) -> None:
        if not items:
            return
        async with self._lock:
            for item in items:
                if "role" not in item:
                    raise ValueError("session items must include a 'role' field")
                self._items.append(dict(item))
                self._seqs.append(self._next_seq)
                self._next_seq += 1

    async def pop_item(self) -> SessionItem | None:
        async with self._lock:
            if not self._items:
                return None
            item = self._items.pop()
            # Keep ``_seqs`` aligned with ``_items``; if a side-loaded
            # row landed past the tracked seqs, just leave the seq
            # bookkeeping alone.
            if len(self._seqs) > len(self._items):
                self._seqs.pop()
            return item

    async def clear_session(self) -> None:
        async with self._lock:
            self._items.clear()
            self._seqs.clear()
            # ``_next_seq`` deliberately keeps climbing so a downstream
            # consumer that cached a higher seq doesn't see it reappear
            # against unrelated data after a clear.

    # -- seq-addressed extensions -----------------------------------------

    def _seq_pairs(self) -> list[tuple[int, dict[str, Any]]]:
        """Return ``[(seq, item)]`` for every item that carries a seq.

        Side-loaded items without a recorded seq are silently dropped —
        the seq-addressed surface deals only in items that went through
        :meth:`add_items` (or a fork seed). This is intentional: a row
        without a seq has no stable address to refer to it by.
        """
        return [
            (self._seqs[i], self._items[i]) for i in range(min(len(self._items), len(self._seqs)))
        ]

    async def get_items_with_seq(self, limit: int | None = None) -> list[tuple[int, SessionItem]]:
        """Return ``[(seq, item), ...]`` in insertion order."""
        async with self._lock:
            rows = self._seq_pairs()
            if limit is None or limit >= len(rows):
                return rows
            if limit <= 0:
                return []
            return rows[-limit:]

    async def replay_after(self, last_seq: int) -> list[tuple[int, SessionItem]]:
        """Return items strictly after ``last_seq``.

        Raises :class:`SessionForkError` if ``last_seq`` is non-zero and
        does not match any item — a typo silently degrading to "replay
        everything" would lose data.
        """
        if last_seq < 0:
            raise SessionForkError(f"invalid last_seq: {last_seq}")
        async with self._lock:
            rows = self._seq_pairs()
            if last_seq == 0:
                return rows
            if not any(seq == last_seq for seq, _ in rows):
                raise SessionForkError(
                    f"last_seq {last_seq} not found in session {self.session_id}"
                )
            return [(seq, it) for seq, it in rows if seq > last_seq]

    async def fork(self, dest_session_id: str, src_seq: int = 0) -> str:
        """Branch this session into ``dest_session_id`` at the checkpoint.

        ``src_seq=0`` forks the whole history; any positive value forks
        through that seq inclusive. The destination must not already
        have a pending fork-seed waiting — overwriting one silently
        would lose the prior fork.
        """
        if not dest_session_id:
            raise SessionForkError("dest_session_id is required")
        if dest_session_id == self.session_id:
            raise SessionForkError("src and dest must differ")
        if src_seq < 0:
            raise SessionForkError(f"invalid src_seq: {src_seq}")
        async with self._lock:
            rows = self._seq_pairs()
            if not rows:
                raise SessionForkError(f"source session {self.session_id} is empty")
            if src_seq > 0:
                cut = None
                for i, (seq, _) in enumerate(rows):
                    if seq == src_seq:
                        cut = i + 1
                        break
                if cut is None:
                    raise SessionForkError(
                        f"src_seq {src_seq} not found in session {self.session_id}"
                    )
                rows = rows[:cut]

            with InMemorySession._fork_seeds_lock:
                if dest_session_id in InMemorySession._fork_seeds:
                    raise SessionForkError(f"destination session {dest_session_id} already exists")
                # Deep-copy each item so future mutations to the source
                # don't leak into the fork (and vice versa).
                InMemorySession._fork_seeds[dest_session_id] = [(seq, dict(it)) for seq, it in rows]
            return dest_session_id


# ---------------------------------------------------------------------------
# SQLite implementation
# ---------------------------------------------------------------------------


# Base DDL — creates the table and the original rowid-based index on
# fresh databases. The ``seq`` column is added by
# :meth:`SQLiteSession._migrate_schema` so a pre-retrofit database (no
# ``seq`` column) doesn't choke on a CREATE INDEX referencing a column
# that doesn't exist yet.
_DDL = """
CREATE TABLE IF NOT EXISTS session_items (
    rowid       INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT    NOT NULL,
    seq         INTEGER NOT NULL DEFAULT 0,
    payload     TEXT    NOT NULL,
    created_at  REAL    NOT NULL DEFAULT (julianday('now'))
);
CREATE INDEX IF NOT EXISTS idx_session_items_sid_rowid
    ON session_items(session_id, rowid);
"""


class SQLiteSession(SessionBase):
    """SQLite-backed session storing one row per item.

    Writes are wrapped in a per-instance lock so concurrent ``add_items``
    calls don't interleave INSERTs (SQLite serialises writes anyway, but
    the lock keeps row order predictable from Python's side).

    The seq-addressed extensions (:meth:`replay_after`, :meth:`fork`,
    :meth:`get_items_with_seq`) are implemented in terms of the
    per-session ``seq`` column. An existing pre-retrofit DB gets the
    column added and backfilled — see :meth:`_migrate_schema`.
    """

    def __init__(self, session_id: str, db_path: str | Path = ":memory:") -> None:
        super().__init__(session_id)
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        # Shared connection — SQLite handles its own locking; we set
        # check_same_thread=False so the asyncio executor can run from any
        # worker thread.
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False, isolation_level=None)
        self._write_lock = threading.Lock()
        self._async_lock = asyncio.Lock()
        # Base DDL is safe on every shape (fresh DB, post-retrofit DB,
        # legacy pre-retrofit DB) because it only declares the table +
        # rowid index — both are IF NOT EXISTS, both predate the seq
        # column. The migration then handles the seq column and its
        # index in one place.
        self._conn.executescript(_DDL)
        self._migrate_schema()

    def _migrate_schema(self) -> None:
        """One-shot migration for DBs created before the seq retrofit.

        Two failure modes we need to cover:

        1. The table exists but lacks the ``seq`` column. Add it, then
           backfill seq from rowid order per session_id.
        2. The column exists but holds the zero default (e.g. half-
           migrated). Same backfill pass repairs it.

        Idempotent: a second call is a no-op once everything is non-zero.
        """
        with self._write_lock:
            cols = {
                row[1] for row in self._conn.execute("PRAGMA table_info(session_items)").fetchall()
            }
            if "seq" not in cols:
                # SQLite's ALTER TABLE ADD COLUMN doesn't accept
                # `NOT NULL DEFAULT (expression)` cleanly across all
                # versions, so we add the column with a 0 default then
                # backfill explicitly below.
                self._conn.execute(
                    "ALTER TABLE session_items ADD COLUMN seq INTEGER NOT NULL DEFAULT 0"
                )

            # Single source of truth for the seq-aware index lives in
            # the migration — running it on every open is cheap
            # (IF NOT EXISTS), and it stays close to the column it
            # depends on, so future schema changes don't drift apart.
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_session_items_sid_seq "
                "ON session_items(session_id, seq)"
            )

            # Backfill any rows where seq is still 0 — assign per-session
            # sequence numbers in rowid order. Uses a window function
            # available since SQLite 3.25 (2018).
            needs_backfill = self._conn.execute(
                "SELECT 1 FROM session_items WHERE seq = 0 LIMIT 1"
            ).fetchone()
            if needs_backfill is None:
                return
            self._conn.execute(
                """
                WITH ordered AS (
                    SELECT rowid AS rid,
                           ROW_NUMBER() OVER (
                               PARTITION BY session_id ORDER BY rowid
                           ) AS new_seq
                    FROM session_items
                )
                UPDATE session_items
                SET seq = (SELECT new_seq FROM ordered WHERE rid = session_items.rowid)
                WHERE seq = 0
                """
            )

    async def get_items(self, limit: int | None = None) -> list[SessionItem]:
        def _read() -> list[SessionItem]:
            if limit is None:
                rows = self._conn.execute(
                    "SELECT payload FROM session_items WHERE session_id = ? ORDER BY rowid ASC",
                    (self.session_id,),
                ).fetchall()
                return [json.loads(payload) for (payload,) in rows]
            if limit <= 0:
                return []
            rows = self._conn.execute(
                "SELECT payload FROM session_items WHERE session_id = ? "
                "ORDER BY rowid DESC LIMIT ?",
                (self.session_id, int(limit)),
            ).fetchall()
            return [json.loads(payload) for (payload,) in reversed(rows)]

        return await asyncio.to_thread(_read)

    async def add_items(self, items: list[SessionItem]) -> None:
        if not items:
            return
        # Validate up front so we don't half-write on a bad item.
        for item in items:
            if "role" not in item:
                raise ValueError("session items must include a 'role' field")
        payloads = [json.dumps(dict(item), ensure_ascii=False) for item in items]

        def _write() -> None:
            with self._write_lock:
                row = self._conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) FROM session_items WHERE session_id = ?",
                    (self.session_id,),
                ).fetchone()
                next_seq = int(row[0]) + 1
                rows = [
                    (self.session_id, next_seq + i, payload) for i, payload in enumerate(payloads)
                ]
                self._conn.executemany(
                    "INSERT INTO session_items(session_id, seq, payload) VALUES (?, ?, ?)",
                    rows,
                )

        async with self._async_lock:
            await asyncio.to_thread(_write)

    async def pop_item(self) -> SessionItem | None:
        def _pop() -> SessionItem | None:
            with self._write_lock:
                row = self._conn.execute(
                    "SELECT rowid, payload FROM session_items "
                    "WHERE session_id = ? ORDER BY rowid DESC LIMIT 1",
                    (self.session_id,),
                ).fetchone()
                if row is None:
                    return None
                rowid, payload = row
                self._conn.execute("DELETE FROM session_items WHERE rowid = ?", (rowid,))
                return json.loads(payload)

        return await asyncio.to_thread(_pop)

    async def clear_session(self) -> None:
        def _clear() -> None:
            with self._write_lock:
                self._conn.execute(
                    "DELETE FROM session_items WHERE session_id = ?", (self.session_id,)
                )

        await asyncio.to_thread(_clear)

    # -- seq-addressed extensions -----------------------------------------

    async def get_items_with_seq(self, limit: int | None = None) -> list[tuple[int, SessionItem]]:
        """Return ``[(seq, item), ...]`` in insertion order."""

        def _read() -> list[tuple[int, SessionItem]]:
            if limit is None:
                rows = self._conn.execute(
                    "SELECT seq, payload FROM session_items "
                    "WHERE session_id = ? ORDER BY rowid ASC",
                    (self.session_id,),
                ).fetchall()
                return [(int(seq), json.loads(p)) for seq, p in rows]
            if limit <= 0:
                return []
            rows = self._conn.execute(
                "SELECT seq, payload FROM session_items "
                "WHERE session_id = ? ORDER BY rowid DESC LIMIT ?",
                (self.session_id, int(limit)),
            ).fetchall()
            return [(int(seq), json.loads(p)) for seq, p in reversed(rows)]

        return await asyncio.to_thread(_read)

    async def replay_after(self, last_seq: int) -> list[tuple[int, SessionItem]]:
        """Return items strictly after ``last_seq``.

        Raises :class:`SessionForkError` if ``last_seq`` is non-zero and
        does not anchor an existing item.
        """
        if last_seq < 0:
            raise SessionForkError(f"invalid last_seq: {last_seq}")

        def _read() -> list[tuple[int, SessionItem]]:
            if last_seq == 0:
                rows = self._conn.execute(
                    "SELECT seq, payload FROM session_items WHERE session_id = ? ORDER BY seq ASC",
                    (self.session_id,),
                ).fetchall()
                return [(int(seq), json.loads(p)) for seq, p in rows]
            anchor = self._conn.execute(
                "SELECT 1 FROM session_items WHERE session_id = ? AND seq = ?",
                (self.session_id, int(last_seq)),
            ).fetchone()
            if anchor is None:
                raise SessionForkError(
                    f"last_seq {last_seq} not found in session {self.session_id}"
                )
            rows = self._conn.execute(
                "SELECT seq, payload FROM session_items "
                "WHERE session_id = ? AND seq > ? ORDER BY seq ASC",
                (self.session_id, int(last_seq)),
            ).fetchall()
            return [(int(seq), json.loads(p)) for seq, p in rows]

        return await asyncio.to_thread(_read)

    async def fork(self, dest_session_id: str, src_seq: int = 0) -> str:
        """Branch this session into ``dest_session_id`` at ``src_seq``.

        ``src_seq=0`` copies the entire history. Validates the seq
        exists in the source; rejects pre-existing destinations.
        """
        if not dest_session_id:
            raise SessionForkError("dest_session_id is required")
        if dest_session_id == self.session_id:
            raise SessionForkError("src and dest must differ")
        if src_seq < 0:
            raise SessionForkError(f"invalid src_seq: {src_seq}")

        def _fork() -> str:
            with self._write_lock:
                exists = self._conn.execute(
                    "SELECT 1 FROM session_items WHERE session_id = ? LIMIT 1",
                    (dest_session_id,),
                ).fetchone()
                if exists is not None:
                    raise SessionForkError(f"destination session {dest_session_id} already exists")
                if src_seq > 0:
                    anchor = self._conn.execute(
                        "SELECT 1 FROM session_items WHERE session_id = ? AND seq = ?",
                        (self.session_id, int(src_seq)),
                    ).fetchone()
                    if anchor is None:
                        raise SessionForkError(
                            f"src_seq {src_seq} not found in session {self.session_id}"
                        )
                    rows = self._conn.execute(
                        "SELECT seq, payload FROM session_items "
                        "WHERE session_id = ? AND seq <= ? ORDER BY seq ASC",
                        (self.session_id, int(src_seq)),
                    ).fetchall()
                else:
                    rows = self._conn.execute(
                        "SELECT seq, payload FROM session_items "
                        "WHERE session_id = ? ORDER BY seq ASC",
                        (self.session_id,),
                    ).fetchall()
                if not rows:
                    raise SessionForkError(f"source session {self.session_id} is empty")
                # Seq numbers are preserved in the fork, so a client that
                # was tracking seq N in the source can keep that anchor.
                self._conn.executemany(
                    "INSERT INTO session_items(session_id, seq, payload) VALUES (?, ?, ?)",
                    [(dest_session_id, int(seq), payload) for seq, payload in rows],
                )
                return dest_session_id

        async with self._async_lock:
            return await asyncio.to_thread(_fork)

    def close(self) -> None:
        with self._write_lock:
            self._conn.close()
