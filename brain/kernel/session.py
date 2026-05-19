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
    "SessionProtocol",
]


SessionItem = Mapping[str, Any]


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
    """Dict-backed session; not durable, safe for tests."""

    def __init__(self, session_id: str) -> None:
        super().__init__(session_id)
        self._items: list[dict[str, Any]] = []
        self._lock = asyncio.Lock()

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

    async def pop_item(self) -> SessionItem | None:
        async with self._lock:
            if not self._items:
                return None
            return self._items.pop()

    async def clear_session(self) -> None:
        async with self._lock:
            self._items.clear()


# ---------------------------------------------------------------------------
# SQLite implementation
# ---------------------------------------------------------------------------


_DDL = """
CREATE TABLE IF NOT EXISTS session_items (
    rowid       INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT    NOT NULL,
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
        self._conn.executescript(_DDL)
        self._write_lock = threading.Lock()
        self._async_lock = asyncio.Lock()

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
        payloads: list[tuple[str, str]] = []
        for item in items:
            if "role" not in item:
                raise ValueError("session items must include a 'role' field")
            payloads.append((self.session_id, json.dumps(dict(item), ensure_ascii=False)))

        def _write() -> None:
            with self._write_lock:
                self._conn.executemany(
                    "INSERT INTO session_items(session_id, payload) VALUES (?, ?)",
                    payloads,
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

    def close(self) -> None:
        with self._write_lock:
            self._conn.close()
