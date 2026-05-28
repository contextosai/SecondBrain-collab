"""Parent/child ledger of agent spawn edges.

Models the runtime topology of an agent run: every time agent A
spawns sub-agent B (via :mod:`brain.kernel.agent_as_tool` or any
future delegation path), an edge ``(A.thread_id → B.thread_id,
status=open)`` is upserted. When B finishes, the edge transitions to
``status=closed`` (with optional success flag, or ``failed`` /
``cancelled`` on failure or interruption).

This is a *ledger*, not a graph database. Three questions it can
answer:

1. Who spawned this child? — :meth:`AgentGraphStore.get_spawn_edge`.
2. Who are this parent's direct children (optionally filtered by
   status)? — :meth:`AgentGraphStore.list_children`.
3. What's still running anywhere under this root? — BFS via
   :meth:`AgentGraphStore.list_descendants` with
   ``status_filter={OPEN}``.

Two implementations are bundled: :class:`InMemoryAgentGraphStore` for
tests and ephemeral runs and :class:`SQLiteAgentGraphStore` for
durable ledgering. Both implement the same :class:`AgentGraphStore`
:class:`typing.Protocol`. New backends only need to expose the same
methods.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from brain.kernel.sqlite_resilience import open_sqlite_with_wal_fallback

__all__ = [
    "AgentGraphStore",
    "InMemoryAgentGraphStore",
    "SQLiteAgentGraphStore",
    "SpawnEdge",
    "SpawnEdgeStatus",
]


_LOG = logging.getLogger(__name__)


class SpawnEdgeStatus(StrEnum):
    """Lifecycle status of one spawn edge.

    The four-state model mirrors how the runner can leave a sub-agent:

    * ``OPEN`` — the subagent is still running (start emitted, no stop yet)
    * ``CLOSED`` — the subagent returned successfully
    * ``FAILED`` — the subagent raised or its :class:`RunResult` carried an error
    * ``CANCELLED`` — the parent or operator cancelled the subagent
    """

    OPEN = "open"
    CLOSED = "closed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class SpawnEdge:
    """One persisted parent → child spawn relationship."""

    parent_thread_id: str
    child_thread_id: str
    subagent_name: str
    status: SpawnEdgeStatus
    parent_call_id: str | None = None
    created_at: float = 0.0  # unix seconds
    updated_at: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class AgentGraphStore(Protocol):
    """Async ledger of parent→child spawn edges.

    All methods are async so a SQLite-backed store can offload I/O via
    :func:`asyncio.to_thread`. In-memory stores can implement them as
    cheap async wrappers.
    """

    async def upsert_spawn_edge(
        self,
        *,
        parent_thread_id: str,
        child_thread_id: str,
        subagent_name: str,
        status: SpawnEdgeStatus = SpawnEdgeStatus.OPEN,
        parent_call_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> SpawnEdge:
        """Insert or update the edge keyed by ``child_thread_id``.

        Reinserting the same child updates ``parent_thread_id``,
        ``subagent_name``, ``status``, ``parent_call_id``, and
        ``metadata`` (merge or replace is up to the impl — both
        bundled impls *replace* metadata to keep semantics
        predictable). ``created_at`` is preserved on update;
        ``updated_at`` is bumped.
        """
        ...

    async def set_spawn_edge_status(
        self,
        *,
        child_thread_id: str,
        status: SpawnEdgeStatus,
        metadata: dict[str, Any] | None = None,
    ) -> SpawnEdge | None:
        """Transition an existing edge's status. ``None`` if unknown child."""
        ...

    async def get_spawn_edge(self, child_thread_id: str) -> SpawnEdge | None:
        """Return the edge for ``child_thread_id`` or ``None``."""
        ...

    async def list_children(
        self,
        parent_thread_id: str,
        *,
        status_filter: Iterable[SpawnEdgeStatus] | None = None,
    ) -> list[SpawnEdge]:
        """Direct children of ``parent_thread_id``, optionally status-filtered."""
        ...

    async def list_descendants(
        self,
        root_thread_id: str,
        *,
        status_filter: Iterable[SpawnEdgeStatus] | None = None,
        max_depth: int | None = None,
    ) -> list[SpawnEdge]:
        """Breadth-first traversal of descendants under ``root_thread_id``.

        ``status_filter`` is applied to *every* traversed edge — closed
        edges are not followed even if their grandchildren are open.
        ``max_depth`` caps the number of BFS layers; ``None`` means
        unbounded.
        """
        ...

    async def close(self) -> None:
        """Release any held resources (e.g. the SQLite connection)."""
        ...


# ---------------------------------------------------------------------------
# Helpers shared by both impls
# ---------------------------------------------------------------------------


def _normalize_filter(
    status_filter: Iterable[SpawnEdgeStatus] | None,
) -> frozenset[SpawnEdgeStatus] | None:
    """Coerce a status filter into a frozenset (or None for 'all')."""
    if status_filter is None:
        return None
    # Tolerate raw strings — they coerce cleanly into StrEnum members.
    coerced = frozenset(SpawnEdgeStatus(s) for s in status_filter)
    if not coerced:
        # Empty filter = match nothing. Distinguish from None ("all").
        return coerced
    return coerced


def _bfs_descendants(
    root: str,
    children_of: Any,  # callable: str -> list[SpawnEdge]
    *,
    max_depth: int | None,
) -> list[SpawnEdge]:
    """Generic BFS used by both backends after they expose ``children_of``.

    Returns edges layer-by-layer. Cycles (a child appearing as an
    ancestor) are skipped with a warning so we never hang on a corrupt
    ledger.
    """
    out: list[SpawnEdge] = []
    visited: set[str] = {root}
    # Each entry is (thread_id, depth_of_thread).
    queue: deque[tuple[str, int]] = deque()
    queue.append((root, 0))
    while queue:
        parent_id, depth = queue.popleft()
        if max_depth is not None and depth >= max_depth:
            continue
        for edge in children_of(parent_id):
            child = edge.child_thread_id
            if child in visited:
                _LOG.warning(
                    "agent_graph_store: cycle detected at child=%s (already-seen ancestor); "
                    "skipping branch under root=%s",
                    child,
                    root,
                )
                continue
            visited.add(child)
            out.append(edge)
            queue.append((child, depth + 1))
    return out


# ---------------------------------------------------------------------------
# In-memory implementation
# ---------------------------------------------------------------------------


class InMemoryAgentGraphStore:
    """Process-local, ephemeral :class:`AgentGraphStore`.

    Backed by two dicts (child→edge, parent→ordered list of child ids).
    A single :class:`asyncio.Lock` serialises all mutations so two
    coroutines upserting the same child don't race.
    """

    def __init__(self) -> None:
        self._edges: dict[str, SpawnEdge] = {}
        # parent_thread_id → list of child ids, preserving insert order.
        self._children: dict[str, list[str]] = {}
        self._lock = asyncio.Lock()

    async def upsert_spawn_edge(
        self,
        *,
        parent_thread_id: str,
        child_thread_id: str,
        subagent_name: str,
        status: SpawnEdgeStatus = SpawnEdgeStatus.OPEN,
        parent_call_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> SpawnEdge:
        async with self._lock:
            now = time.time()
            existing = self._edges.get(child_thread_id)
            created_at = existing.created_at if existing is not None else now
            # When the parent changes on re-insert we have to detach
            # from the old parent's child list so list_children doesn't
            # report a stale link.
            if existing is not None and existing.parent_thread_id != parent_thread_id:
                old_list = self._children.get(existing.parent_thread_id, [])
                if child_thread_id in old_list:
                    old_list.remove(child_thread_id)
            edge = SpawnEdge(
                parent_thread_id=parent_thread_id,
                child_thread_id=child_thread_id,
                subagent_name=subagent_name,
                status=SpawnEdgeStatus(status),
                parent_call_id=parent_call_id,
                created_at=created_at,
                updated_at=now,
                metadata=dict(metadata or {}),
            )
            self._edges[child_thread_id] = edge
            child_list = self._children.setdefault(parent_thread_id, [])
            if child_thread_id not in child_list:
                child_list.append(child_thread_id)
            return edge

    async def set_spawn_edge_status(
        self,
        *,
        child_thread_id: str,
        status: SpawnEdgeStatus,
        metadata: dict[str, Any] | None = None,
    ) -> SpawnEdge | None:
        async with self._lock:
            existing = self._edges.get(child_thread_id)
            if existing is None:
                return None
            now = time.time()
            new_meta = dict(metadata) if metadata is not None else dict(existing.metadata)
            updated = SpawnEdge(
                parent_thread_id=existing.parent_thread_id,
                child_thread_id=existing.child_thread_id,
                subagent_name=existing.subagent_name,
                status=SpawnEdgeStatus(status),
                parent_call_id=existing.parent_call_id,
                created_at=existing.created_at,
                updated_at=now,
                metadata=new_meta,
            )
            self._edges[child_thread_id] = updated
            return updated

    async def get_spawn_edge(self, child_thread_id: str) -> SpawnEdge | None:
        async with self._lock:
            return self._edges.get(child_thread_id)

    async def list_children(
        self,
        parent_thread_id: str,
        *,
        status_filter: Iterable[SpawnEdgeStatus] | None = None,
    ) -> list[SpawnEdge]:
        wanted = _normalize_filter(status_filter)
        async with self._lock:
            ids = list(self._children.get(parent_thread_id, ()))
            edges = [self._edges[i] for i in ids if i in self._edges]
        if wanted is None:
            return edges
        return [e for e in edges if e.status in wanted]

    async def list_descendants(
        self,
        root_thread_id: str,
        *,
        status_filter: Iterable[SpawnEdgeStatus] | None = None,
        max_depth: int | None = None,
    ) -> list[SpawnEdge]:
        wanted = _normalize_filter(status_filter)
        async with self._lock:
            snapshot_children = {p: list(ids) for p, ids in self._children.items()}
            snapshot_edges = dict(self._edges)

        def children_of(parent_id: str) -> list[SpawnEdge]:
            ids = snapshot_children.get(parent_id, ())
            edges = [snapshot_edges[i] for i in ids if i in snapshot_edges]
            if wanted is not None:
                edges = [e for e in edges if e.status in wanted]
            return edges

        return _bfs_descendants(root_thread_id, children_of, max_depth=max_depth)

    async def close(self) -> None:  # pragma: no cover — nothing to release
        return None


# ---------------------------------------------------------------------------
# SQLite implementation
# ---------------------------------------------------------------------------


_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_spawn_edges (
    parent_thread_id TEXT NOT NULL,
    child_thread_id  TEXT NOT NULL PRIMARY KEY,
    subagent_name    TEXT NOT NULL,
    status           TEXT NOT NULL CHECK(status IN ('open','closed','failed','cancelled')),
    parent_call_id   TEXT,
    created_at       REAL NOT NULL,
    updated_at       REAL NOT NULL,
    metadata_json    TEXT
);
CREATE INDEX IF NOT EXISTS idx_spawn_edges_parent ON agent_spawn_edges(parent_thread_id);
CREATE INDEX IF NOT EXISTS idx_spawn_edges_status ON agent_spawn_edges(status);
"""


def _row_to_edge(row: tuple[Any, ...]) -> SpawnEdge:
    parent, child, name, status, call_id, created_at, updated_at, meta_json = row
    return SpawnEdge(
        parent_thread_id=parent,
        child_thread_id=child,
        subagent_name=name,
        status=SpawnEdgeStatus(status),
        parent_call_id=call_id,
        created_at=float(created_at),
        updated_at=float(updated_at),
        metadata=json.loads(meta_json) if meta_json else {},
    )


_ROW_COLUMNS = (
    "parent_thread_id, child_thread_id, subagent_name, status, "
    "parent_call_id, created_at, updated_at, metadata_json"
)


class SQLiteAgentGraphStore:
    """Durable :class:`AgentGraphStore` backed by SQLite (WAL-preferred).

    Construct via :meth:`open` so the schema is created and the WAL
    fallback (NFS / SMB) is handled. Direct ``__init__`` is reserved
    for callers (notably tests) that hand in an already-open
    connection.

    All SQL runs through :func:`asyncio.to_thread` and a single
    :class:`threading.Lock` so concurrent writes from coroutines /
    threads serialise cleanly. SQLite's own busy-timeout further
    guards against rare contention with external readers.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        *,
        journal_mode: str = "wal",
        path: Path | None = None,
    ) -> None:
        self._conn = connection
        self._journal_mode = journal_mode
        self._path = path
        self._lock = threading.Lock()
        self._closed = False
        # Ensure schema exists; idempotent.
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------

    @classmethod
    def open(cls, db_path: str | Path) -> SQLiteAgentGraphStore:
        """Open *db_path*, prefer WAL, create the schema if missing.

        ``check_same_thread=False`` is required: every public method
        offloads I/O via :func:`asyncio.to_thread`, which runs work on
        the default thread pool. Cross-thread access is safe here
        because the store's own :class:`threading.Lock` serialises
        every connection touch.
        """
        result = open_sqlite_with_wal_fallback(db_path, check_same_thread=False)
        return cls(result.connection, journal_mode=result.journal_mode, path=Path(db_path))

    @property
    def journal_mode(self) -> str:
        return self._journal_mode

    @property
    def path(self) -> Path | None:
        return self._path

    # ------------------------------------------------------------------
    # Mutations
    # ------------------------------------------------------------------

    def _upsert_sync(
        self,
        *,
        parent_thread_id: str,
        child_thread_id: str,
        subagent_name: str,
        status: SpawnEdgeStatus,
        parent_call_id: str | None,
        metadata: dict[str, Any] | None,
    ) -> SpawnEdge:
        with self._lock:
            now = time.time()
            cur = self._conn.execute(
                "SELECT created_at FROM agent_spawn_edges WHERE child_thread_id = ?",
                (child_thread_id,),
            )
            row = cur.fetchone()
            created_at = float(row[0]) if row else now
            meta_json = json.dumps(metadata) if metadata else None
            self._conn.execute(
                "INSERT INTO agent_spawn_edges "
                "(parent_thread_id, child_thread_id, subagent_name, status, "
                "parent_call_id, created_at, updated_at, metadata_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(child_thread_id) DO UPDATE SET "
                "parent_thread_id=excluded.parent_thread_id, "
                "subagent_name=excluded.subagent_name, "
                "status=excluded.status, "
                "parent_call_id=excluded.parent_call_id, "
                "updated_at=excluded.updated_at, "
                "metadata_json=excluded.metadata_json",
                (
                    parent_thread_id,
                    child_thread_id,
                    subagent_name,
                    SpawnEdgeStatus(status).value,
                    parent_call_id,
                    created_at,
                    now,
                    meta_json,
                ),
            )
            self._conn.commit()
            return SpawnEdge(
                parent_thread_id=parent_thread_id,
                child_thread_id=child_thread_id,
                subagent_name=subagent_name,
                status=SpawnEdgeStatus(status),
                parent_call_id=parent_call_id,
                created_at=created_at,
                updated_at=now,
                metadata=dict(metadata or {}),
            )

    async def upsert_spawn_edge(
        self,
        *,
        parent_thread_id: str,
        child_thread_id: str,
        subagent_name: str,
        status: SpawnEdgeStatus = SpawnEdgeStatus.OPEN,
        parent_call_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> SpawnEdge:
        return await asyncio.to_thread(
            self._upsert_sync,
            parent_thread_id=parent_thread_id,
            child_thread_id=child_thread_id,
            subagent_name=subagent_name,
            status=status,
            parent_call_id=parent_call_id,
            metadata=metadata,
        )

    def _set_status_sync(
        self,
        *,
        child_thread_id: str,
        status: SpawnEdgeStatus,
        metadata: dict[str, Any] | None,
    ) -> SpawnEdge | None:
        with self._lock:
            cur = self._conn.execute(
                f"SELECT {_ROW_COLUMNS} FROM agent_spawn_edges WHERE child_thread_id = ?",
                (child_thread_id,),
            )
            row = cur.fetchone()
            if row is None:
                return None
            existing = _row_to_edge(row)
            now = time.time()
            if metadata is not None:
                new_meta = dict(metadata)
                meta_json: str | None = json.dumps(new_meta)
            else:
                new_meta = existing.metadata
                meta_json = json.dumps(new_meta) if new_meta else None
            self._conn.execute(
                "UPDATE agent_spawn_edges "
                "SET status = ?, updated_at = ?, metadata_json = ? "
                "WHERE child_thread_id = ?",
                (SpawnEdgeStatus(status).value, now, meta_json, child_thread_id),
            )
            self._conn.commit()
            return SpawnEdge(
                parent_thread_id=existing.parent_thread_id,
                child_thread_id=existing.child_thread_id,
                subagent_name=existing.subagent_name,
                status=SpawnEdgeStatus(status),
                parent_call_id=existing.parent_call_id,
                created_at=existing.created_at,
                updated_at=now,
                metadata=new_meta,
            )

    async def set_spawn_edge_status(
        self,
        *,
        child_thread_id: str,
        status: SpawnEdgeStatus,
        metadata: dict[str, Any] | None = None,
    ) -> SpawnEdge | None:
        return await asyncio.to_thread(
            self._set_status_sync,
            child_thread_id=child_thread_id,
            status=status,
            metadata=metadata,
        )

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    def _get_sync(self, child_thread_id: str) -> SpawnEdge | None:
        with self._lock:
            cur = self._conn.execute(
                f"SELECT {_ROW_COLUMNS} FROM agent_spawn_edges WHERE child_thread_id = ?",
                (child_thread_id,),
            )
            row = cur.fetchone()
        return _row_to_edge(row) if row else None

    async def get_spawn_edge(self, child_thread_id: str) -> SpawnEdge | None:
        return await asyncio.to_thread(self._get_sync, child_thread_id)

    def _list_children_sync(
        self,
        parent_thread_id: str,
        wanted: frozenset[SpawnEdgeStatus] | None,
    ) -> list[SpawnEdge]:
        with self._lock:
            cur = self._conn.execute(
                f"SELECT {_ROW_COLUMNS} FROM agent_spawn_edges "
                "WHERE parent_thread_id = ? ORDER BY created_at ASC, child_thread_id ASC",
                (parent_thread_id,),
            )
            rows = cur.fetchall()
        edges = [_row_to_edge(r) for r in rows]
        if wanted is None:
            return edges
        return [e for e in edges if e.status in wanted]

    async def list_children(
        self,
        parent_thread_id: str,
        *,
        status_filter: Iterable[SpawnEdgeStatus] | None = None,
    ) -> list[SpawnEdge]:
        wanted = _normalize_filter(status_filter)
        return await asyncio.to_thread(self._list_children_sync, parent_thread_id, wanted)

    def _list_descendants_sync(
        self,
        root_thread_id: str,
        wanted: frozenset[SpawnEdgeStatus] | None,
        max_depth: int | None,
    ) -> list[SpawnEdge]:
        # One snapshot under the lock, then BFS purely in Python.
        with self._lock:
            cur = self._conn.execute(
                f"SELECT {_ROW_COLUMNS} FROM agent_spawn_edges "
                "ORDER BY created_at ASC, child_thread_id ASC"
            )
            rows = cur.fetchall()
        all_edges = [_row_to_edge(r) for r in rows]
        by_parent: dict[str, list[SpawnEdge]] = {}
        for e in all_edges:
            by_parent.setdefault(e.parent_thread_id, []).append(e)

        def children_of(parent_id: str) -> list[SpawnEdge]:
            edges = by_parent.get(parent_id, [])
            if wanted is not None:
                edges = [e for e in edges if e.status in wanted]
            return edges

        return _bfs_descendants(root_thread_id, children_of, max_depth=max_depth)

    async def list_descendants(
        self,
        root_thread_id: str,
        *,
        status_filter: Iterable[SpawnEdgeStatus] | None = None,
        max_depth: int | None = None,
    ) -> list[SpawnEdge]:
        wanted = _normalize_filter(status_filter)
        return await asyncio.to_thread(
            self._list_descendants_sync, root_thread_id, wanted, max_depth
        )

    async def close(self) -> None:
        await asyncio.to_thread(self._close_sync)

    def _close_sync(self) -> None:
        with self._lock:
            if self._closed:
                return
            try:
                self._conn.close()
            finally:
                self._closed = True
