"""Append-only execution lifecycle log for crash-resumable agent runs.

The session log (see :mod:`brain.kernel.session`) captures the
user-visible transcript. That's enough for "what did the user and agent
say?" but it can't answer two questions a crash-resumable runtime
needs:

1. **Mid-execution, what was in flight when we died?** If the agent
   crashed between asking the model and writing the assistant message
   back, the session has no marker for that. An append-only execution
   log records ``PENDING`` the moment a run starts, so the recovery
   loop can find it.

2. **Is this resumption legitimate?** If a paused exec was started by
   agent ``coding`` and a recovery attempt tries to resume it as
   ``planner``, the transcript would silently corrupt. The execution
   log pins the original ``agent_id`` and rejects mismatched resumes.

Storage shape mirrors :mod:`brain.kernel.session` so the same SQLite
file holds both. A single ``execution_log`` table, append-only, indexed
by ``exec_id`` for lifecycle reads and by ``session_id`` for the
"any pending execs for this session?" query.

States
======

* ``PENDING``  — exec started, work is in flight.
* ``COMPLETED`` — exec finished cleanly.
* ``FAILED``   — exec terminated with an error.

Lifecycle is *append-only*: a ``COMPLETED`` row is just the latest
state for that ``exec_id``. The full audit trail is preserved so a
postmortem can see every output the agent emitted, even across a
crash.

In-flight tracking
==================

:class:`InFlightTracker` is a process-local single-writer guard. It
returns ``(was_in_flight, release)`` from :meth:`acquire`; callers
decide whether to reject the second writer or queue it. Distributed
deployments need a real lock service — this one only protects against
two threads in the same process stepping on each other.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "ExecutionEvent",
    "ExecutionLog",
    "ExecutionLogError",
    "ExecutionState",
    "InFlightTracker",
    "InMemoryExecutionLog",
    "PendingExec",
    "SQLiteExecutionLog",
    "new_exec_id",
]


class ExecutionLogError(RuntimeError):
    """Raised when an append/resume operation cannot be completed safely.

    Single error type because every caller handles all the failure modes
    identically (surface the message, bail). The string carries the
    detail — agent-id mismatch, missing exec, invalid state transition,
    etc.
    """


class ExecutionState:
    """String enum-equivalent for an :class:`ExecutionEvent`.

    String constants instead of :class:`enum.Enum` so JSON round-trips
    work without a custom encoder.
    """

    PENDING = "pending"
    COMPLETED = "completed"
    FAILED = "failed"

    _VALID = frozenset({PENDING, COMPLETED, FAILED})

    @classmethod
    def validate(cls, value: str) -> str:
        if value not in cls._VALID:
            raise ExecutionLogError(f"invalid execution state: {value!r}")
        return value


def new_exec_id() -> str:
    """Mint a fresh ``exec_id``. Caller is free to use its own scheme."""
    return uuid.uuid4().hex


_Item = Mapping[str, Any]


@dataclass(slots=True)
class ExecutionEvent:
    """A single append into the execution log.

    Each lifecycle transition writes one of these. The latest event for
    a given ``exec_id`` (highest ``timestamp``, settled by tie-break on
    rowid in SQLite) is the canonical current state.

    ``inputs`` carry the messages handed to the agent for *this attempt*
    so a resumption knows what the original prompt was. ``outputs``
    carry whatever the agent emitted before the event was written —
    useful for crash recovery (an agent that streamed three messages
    and then died still has those three durably stored).

    ``error`` is only populated on FAILED events; the message is the
    short human-readable description, not a stack trace. Stash full
    diagnostic dumps elsewhere if you need them.

    ``parent_exec_id`` links a child exec to the parent that spawned
    it. Set on the child's PENDING start row by lifecycle helpers like
    :meth:`ExecutionLog.start_child`. Empty string for root execs.
    """

    exec_id: str
    session_id: str = ""
    agent_id: str = ""
    state: str = ExecutionState.PENDING
    inputs: list[dict[str, Any]] = field(default_factory=list)
    outputs: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""
    timestamp: float = field(default_factory=time.time)
    parent_exec_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "exec_id": self.exec_id,
            "session_id": self.session_id,
            "agent_id": self.agent_id,
            "state": self.state,
            "inputs": [dict(it) for it in self.inputs],
            "outputs": [dict(it) for it in self.outputs],
            "error": self.error,
            "timestamp": self.timestamp,
            "parent_exec_id": self.parent_exec_id,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ExecutionEvent":
        return cls(
            exec_id=str(data["exec_id"]),
            session_id=str(data.get("session_id", "")),
            agent_id=str(data.get("agent_id", "")),
            state=ExecutionState.validate(str(data.get("state", ExecutionState.PENDING))),
            inputs=[dict(it) for it in data.get("inputs") or []],
            outputs=[dict(it) for it in data.get("outputs") or []],
            error=str(data.get("error", "")),
            timestamp=float(data.get("timestamp", time.time())),
            parent_exec_id=str(data.get("parent_exec_id", "")),
        )


@dataclass(slots=True, frozen=True)
class PendingExec:
    """A summary row for the ``find_pending`` query."""

    exec_id: str
    session_id: str
    agent_id: str
    started_at: float


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class ExecutionLog(Protocol):
    """The minimal interface every execution log must implement.

    All methods are async so the implementation can offload heavy work
    to a thread pool (the SQLite backend does this; the in-memory one
    just returns immediately).

    The lifecycle helpers (:meth:`start`, :meth:`record_outputs`,
    :meth:`complete`, :meth:`fail`) are wrappers around :meth:`append`
    with the right state set — they're on the Protocol because every
    caller wants them and copy-pasting the state values across call
    sites is the kind of footgun that drifts over time.
    """

    async def append(self, event: ExecutionEvent) -> None: ...

    async def events(self, exec_id: str) -> list[ExecutionEvent]: ...

    async def latest_state(self, exec_id: str) -> str: ...

    async def find_pending(self, session_id: str) -> list[PendingExec]: ...

    async def find_all_pending(self) -> list[PendingExec]: ...

    async def find_pending_sessions(self) -> list[str]: ...

    async def resume_check(self, exec_id: str, agent_id: str) -> ExecutionEvent: ...

    async def start(
        self,
        exec_id: str,
        session_id: str,
        agent_id: str,
        inputs: Iterable[_Item] | None = None,
        *,
        parent_exec_id: str = "",
    ) -> None: ...

    async def record_outputs(self, exec_id: str, outputs: Iterable[_Item]) -> None: ...

    async def complete(self, exec_id: str) -> None: ...

    async def fail(self, exec_id: str, error: str) -> None: ...

    async def find_children(self, parent_exec_id: str) -> list[str]: ...

    async def delete(self, exec_id: str) -> None: ...

    async def close(self) -> None: ...


# ---------------------------------------------------------------------------
# Lifecycle helpers shared between backends
# ---------------------------------------------------------------------------


def _event_for(
    exec_id: str,
    state: str,
    *,
    session_id: str = "",
    agent_id: str = "",
    inputs: Iterable[_Item] | None = None,
    outputs: Iterable[_Item] | None = None,
    error: str = "",
    parent_exec_id: str = "",
) -> ExecutionEvent:
    """Build a validated :class:`ExecutionEvent`.

    Centralised so the lifecycle wrappers in both backends share the
    same construction shape (and therefore the same validation rules)
    instead of each spelling it out.
    """
    if not exec_id:
        raise ExecutionLogError("exec_id is required")
    if parent_exec_id and parent_exec_id == exec_id:
        raise ExecutionLogError(
            f"parent_exec_id {parent_exec_id!r} cannot equal exec_id (no self-parents)"
        )
    ExecutionState.validate(state)
    return ExecutionEvent(
        exec_id=exec_id,
        session_id=session_id,
        agent_id=agent_id,
        state=state,
        inputs=[dict(it) for it in (inputs or [])],
        outputs=[dict(it) for it in (outputs or [])],
        error=error,
        parent_exec_id=parent_exec_id,
    )


def _check_resume(history: list[ExecutionEvent], exec_id: str, agent_id: str) -> ExecutionEvent:
    """Shared resume-check logic.

    Returns a synthesised :class:`ExecutionEvent` representing what the
    resumer needs to know: the canonical agent_id/session_id from the
    original start (lifecycle wrappers like ``record_outputs`` don't
    re-stamp them) merged with the latest state + error. Raises if
    (a) the exec doesn't exist, (b) it's already terminal, or (c) the
    caller's ``agent_id`` doesn't match what started the exec —
    silently swapping agents would corrupt the transcript.
    """
    if not history:
        raise ExecutionLogError(f"exec_id {exec_id} has no events")
    last = history[-1]
    if last.state == ExecutionState.COMPLETED:
        raise ExecutionLogError(f"exec_id {exec_id} is already completed")
    if last.state == ExecutionState.FAILED:
        raise ExecutionLogError(
            f"exec_id {exec_id} terminated with error: {last.error or 'unknown'}"
        )
    started_agent = next((ev.agent_id for ev in history if ev.agent_id), "")
    started_session = next((ev.session_id for ev in history if ev.session_id), "")
    if started_agent and agent_id and started_agent != agent_id:
        raise ExecutionLogError(
            f"resumption not allowed: exec_id {exec_id} was started by "
            f"{started_agent!r}, attempted resume as {agent_id!r}"
        )
    # Synthesised view: latest state + canonical owner metadata. The
    # latest event's inputs/outputs/timestamp stay verbatim so callers
    # that want them keep getting them.
    return ExecutionEvent(
        exec_id=last.exec_id,
        session_id=started_session or last.session_id,
        agent_id=started_agent or last.agent_id,
        state=last.state,
        inputs=list(last.inputs),
        outputs=list(last.outputs),
        error=last.error,
        timestamp=last.timestamp,
    )


# ---------------------------------------------------------------------------
# In-memory implementation
# ---------------------------------------------------------------------------


class InMemoryExecutionLog:
    """Dict-backed log; not durable, ideal for tests.

    Two indexes maintained side-by-side:

    * ``_by_exec``  — every event, in append order, keyed by ``exec_id``.
    * ``_session_index`` — flat list of ``(exec_id, session_id)`` so
      ``find_pending`` is a single pass.

    The in-memory backend stores per-instance (no class-level shared
    state) so concurrent tests don't see each other's data.
    """

    def __init__(self) -> None:
        self._by_exec: dict[str, list[ExecutionEvent]] = {}
        self._lock = asyncio.Lock()

    async def append(self, event: ExecutionEvent) -> None:
        ExecutionState.validate(event.state)
        if not event.exec_id:
            raise ExecutionLogError("exec_id is required")
        if event.parent_exec_id and event.parent_exec_id == event.exec_id:
            raise ExecutionLogError(f"parent_exec_id {event.parent_exec_id!r} cannot equal exec_id")
        async with self._lock:
            self._by_exec.setdefault(event.exec_id, []).append(
                ExecutionEvent(
                    exec_id=event.exec_id,
                    session_id=event.session_id,
                    agent_id=event.agent_id,
                    state=event.state,
                    inputs=[dict(it) for it in event.inputs],
                    outputs=[dict(it) for it in event.outputs],
                    error=event.error,
                    timestamp=event.timestamp,
                    parent_exec_id=event.parent_exec_id,
                )
            )

    async def events(self, exec_id: str) -> list[ExecutionEvent]:
        async with self._lock:
            return [
                ExecutionEvent(
                    exec_id=ev.exec_id,
                    session_id=ev.session_id,
                    agent_id=ev.agent_id,
                    state=ev.state,
                    inputs=[dict(it) for it in ev.inputs],
                    outputs=[dict(it) for it in ev.outputs],
                    error=ev.error,
                    timestamp=ev.timestamp,
                    parent_exec_id=ev.parent_exec_id,
                )
                for ev in self._by_exec.get(exec_id, [])
            ]

    async def latest_state(self, exec_id: str) -> str:
        async with self._lock:
            history = self._by_exec.get(exec_id, [])
            if not history:
                return ""
            return history[-1].state

    def _pending_view(
        self,
        exec_id: str,
        history: list[ExecutionEvent],
        *,
        session_filter: str | None = None,
    ) -> PendingExec | None:
        """Return a :class:`PendingExec` view if this exec is currently
        PENDING (optionally filtered to ``session_filter``), else None.

        Session ownership is established by the first event carrying a
        session_id; the canonical PENDING/COMPLETED/FAILED state is the
        latest event (lifecycle wrappers like ``complete`` don't re-
        stamp session/agent metadata). Centralising the logic here keeps
        :meth:`find_pending` and :meth:`find_all_pending` from drifting.
        """
        if not history:
            return None
        if history[-1].state != ExecutionState.PENDING:
            return None
        owners = (
            [ev for ev in history if ev.session_id == session_filter]
            if session_filter is not None
            else [ev for ev in history if ev.session_id]
        )
        if session_filter is not None and not owners:
            return None
        session_id = (
            session_filter
            if session_filter is not None
            else (owners[0].session_id if owners else "")
        )
        started_agent = next((ev.agent_id for ev in history if ev.agent_id), "")
        started_at = owners[0].timestamp if owners else history[0].timestamp
        return PendingExec(
            exec_id=exec_id,
            session_id=session_id,
            agent_id=started_agent,
            started_at=started_at,
        )

    async def find_pending(self, session_id: str) -> list[PendingExec]:
        async with self._lock:
            out: list[PendingExec] = []
            for exec_id, history in self._by_exec.items():
                view = self._pending_view(exec_id, history, session_filter=session_id)
                if view is not None:
                    out.append(view)
            out.sort(key=lambda p: p.started_at)
            return out

    async def find_all_pending(self) -> list[PendingExec]:
        """Every PENDING exec across the whole log, regardless of session.

        Daemon-startup pattern: after a crash, walk this once to see
        what's resumable across every session in the DB.
        """
        async with self._lock:
            out: list[PendingExec] = []
            for exec_id, history in self._by_exec.items():
                view = self._pending_view(exec_id, history)
                if view is not None:
                    out.append(view)
            out.sort(key=lambda p: p.started_at)
            return out

    async def find_pending_sessions(self) -> list[str]:
        """Distinct ``session_id`` values that own at least one PENDING exec.

        Empty session_ids (root execs without an owner) are filtered
        out: a daemon scanning for resumable work needs a real handle
        to attach.
        """
        pending = await self.find_all_pending()
        seen: dict[str, float] = {}
        for p in pending:
            if not p.session_id:
                continue
            seen.setdefault(p.session_id, p.started_at)
        # Preserve first-seen order (which is start-time order since
        # find_all_pending already sorted).
        return list(seen.keys())

    async def resume_check(self, exec_id: str, agent_id: str) -> ExecutionEvent:
        async with self._lock:
            history = list(self._by_exec.get(exec_id, []))
        return _check_resume(history, exec_id, agent_id)

    # -- lifecycle wrappers --------------------------------------------------

    async def start(
        self,
        exec_id: str,
        session_id: str,
        agent_id: str,
        inputs: Iterable[_Item] | None = None,
        *,
        parent_exec_id: str = "",
    ) -> None:
        await self.append(
            _event_for(
                exec_id,
                ExecutionState.PENDING,
                session_id=session_id,
                agent_id=agent_id,
                inputs=inputs,
                parent_exec_id=parent_exec_id,
            )
        )

    async def record_outputs(self, exec_id: str, outputs: Iterable[_Item]) -> None:
        await self.append(
            _event_for(
                exec_id,
                ExecutionState.PENDING,
                outputs=outputs,
            )
        )

    async def complete(self, exec_id: str) -> None:
        await self.append(_event_for(exec_id, ExecutionState.COMPLETED))

    async def fail(self, exec_id: str, error: str) -> None:
        await self.append(_event_for(exec_id, ExecutionState.FAILED, error=error))

    async def find_children(self, parent_exec_id: str) -> list[str]:
        """Return child exec_ids that name ``parent_exec_id`` as their parent.

        Walks every stored event; OK for a few hundred execs in-memory.
        Ordered by the child's first-event timestamp so the result
        mirrors spawn order — useful for tree rendering.
        """
        if not parent_exec_id:
            return []
        async with self._lock:
            children: list[tuple[float, str]] = []
            for child_id, history in self._by_exec.items():
                if any(ev.parent_exec_id == parent_exec_id for ev in history):
                    children.append((history[0].timestamp, child_id))
            children.sort(key=lambda pair: pair[0])
            return [cid for _, cid in children]

    async def delete(self, exec_id: str) -> None:
        async with self._lock:
            self._by_exec.pop(exec_id, None)

    async def close(self) -> None:
        return None


# ---------------------------------------------------------------------------
# SQLite implementation
# ---------------------------------------------------------------------------


# Single table, append-only. Indexed by ``exec_id`` for lifecycle reads
# and by ``session_id`` for the "any pending execs?" recovery query.
# ``inputs`` and ``outputs`` ride along as JSON blobs because they're
# never queried — only replayed.
# Base DDL — safe on fresh and pre-retrofit DBs alike (the table grew
# the ``parent_exec_id`` column in a later slice; the migration in
# :meth:`SQLiteExecutionLog._migrate_schema` adds it if absent, with a
# matching index). Keeping the column declaration here too so a brand-
# new DB skips the migration's ALTER TABLE step.
_DDL = """
CREATE TABLE IF NOT EXISTS execution_log (
    rowid       INTEGER PRIMARY KEY AUTOINCREMENT,
    exec_id     TEXT    NOT NULL,
    session_id  TEXT    NOT NULL DEFAULT '',
    agent_id    TEXT    NOT NULL DEFAULT '',
    state       TEXT    NOT NULL,
    inputs      TEXT    NOT NULL DEFAULT '[]',
    outputs     TEXT    NOT NULL DEFAULT '[]',
    error       TEXT    NOT NULL DEFAULT '',
    timestamp   REAL    NOT NULL,
    parent_exec_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_execution_log_exec
    ON execution_log(exec_id, rowid);
CREATE INDEX IF NOT EXISTS idx_execution_log_session
    ON execution_log(session_id, rowid);
"""


class SQLiteExecutionLog:
    """SQLite-backed execution log.

    Shares the same connection-management approach as
    :class:`brain.kernel.session.SQLiteSession`: a single connection
    with ``check_same_thread=False`` plus a process-local write lock so
    multi-threaded callers don't interleave INSERTs. The DDL is
    idempotent (everything is ``IF NOT EXISTS``) so re-opening a
    pre-existing DB is a no-op.

    Defaults to the same database file as the session log so a single
    SQLite file holds both — that way a backup of one is a backup of the
    other.
    """

    DEFAULT_PATH = "sessions.sqlite"

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            self._db_path,
            check_same_thread=False,
            isolation_level=None,
        )
        self._conn.execute("PRAGMA busy_timeout = 10000")
        self._conn.executescript(_DDL)
        self._write_lock = threading.Lock()
        self._async_lock = asyncio.Lock()
        self._migrate_schema()

    def _migrate_schema(self) -> None:
        """Additive migration for DBs created before parent linkage.

        Idempotent: re-running on an already-migrated DB is a no-op
        because every step is ``IF NOT EXISTS`` or column-already-
        present. Older DBs picked up the column with an empty default,
        which is exactly what root execs should look like.
        """
        with self._write_lock:
            cols = {
                row[1] for row in self._conn.execute("PRAGMA table_info(execution_log)").fetchall()
            }
            if "parent_exec_id" not in cols:
                self._conn.execute(
                    "ALTER TABLE execution_log ADD COLUMN parent_exec_id TEXT NOT NULL DEFAULT ''"
                )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_execution_log_parent "
                "ON execution_log(parent_exec_id, rowid)"
            )

    async def append(self, event: ExecutionEvent) -> None:
        ExecutionState.validate(event.state)
        if not event.exec_id:
            raise ExecutionLogError("exec_id is required")
        if event.parent_exec_id and event.parent_exec_id == event.exec_id:
            raise ExecutionLogError(f"parent_exec_id {event.parent_exec_id!r} cannot equal exec_id")
        payload_in = json.dumps([dict(it) for it in event.inputs], ensure_ascii=False)
        payload_out = json.dumps([dict(it) for it in event.outputs], ensure_ascii=False)

        def _write() -> None:
            with self._write_lock:
                self._conn.execute(
                    "INSERT INTO execution_log "
                    "(exec_id, session_id, agent_id, state, inputs, outputs, error, "
                    "timestamp, parent_exec_id) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        event.exec_id,
                        event.session_id,
                        event.agent_id,
                        event.state,
                        payload_in,
                        payload_out,
                        event.error,
                        event.timestamp,
                        event.parent_exec_id,
                    ),
                )

        async with self._async_lock:
            await asyncio.to_thread(_write)

    async def events(self, exec_id: str) -> list[ExecutionEvent]:
        def _read() -> list[ExecutionEvent]:
            rows = self._conn.execute(
                "SELECT exec_id, session_id, agent_id, state, inputs, outputs, error, "
                "timestamp, parent_exec_id "
                "FROM execution_log WHERE exec_id = ? ORDER BY rowid ASC",
                (exec_id,),
            ).fetchall()
            return [
                ExecutionEvent(
                    exec_id=eid,
                    session_id=sid,
                    agent_id=aid,
                    state=state,
                    inputs=json.loads(inp),
                    outputs=json.loads(out),
                    error=err,
                    timestamp=float(ts),
                    parent_exec_id=parent or "",
                )
                for (eid, sid, aid, state, inp, out, err, ts, parent) in rows
            ]

        return await asyncio.to_thread(_read)

    async def latest_state(self, exec_id: str) -> str:
        def _read() -> str:
            row = self._conn.execute(
                "SELECT state FROM execution_log WHERE exec_id = ? ORDER BY rowid DESC LIMIT 1",
                (exec_id,),
            ).fetchone()
            return row[0] if row else ""

        return await asyncio.to_thread(_read)

    async def find_pending(self, session_id: str) -> list[PendingExec]:
        def _read() -> list[PendingExec]:
            # Strategy:
            # 1. List distinct exec_ids for this session.
            # 2. For each, fetch the latest state + the first agent_id
            #    + the first timestamp. Tiny per-row queries are fine —
            #    pending execs are rare by definition.
            rows = self._conn.execute(
                "SELECT DISTINCT exec_id FROM execution_log WHERE session_id = ?",
                (session_id,),
            ).fetchall()
            out: list[PendingExec] = []
            for (exec_id,) in rows:
                # State is the LATEST event regardless of session_id:
                # lifecycle wrappers like ``complete`` / ``fail`` don't
                # re-stamp the session, but they're still the canonical
                # terminal state for this exec_id.
                latest = self._conn.execute(
                    "SELECT state FROM execution_log WHERE exec_id = ? ORDER BY rowid DESC LIMIT 1",
                    (exec_id,),
                ).fetchone()
                if latest is None or latest[0] != ExecutionState.PENDING:
                    continue
                # Session ownership + start agent come from the first
                # event carrying this session_id.
                first = self._conn.execute(
                    "SELECT agent_id, timestamp FROM execution_log WHERE exec_id = ? "
                    "AND session_id = ? ORDER BY rowid ASC LIMIT 1",
                    (exec_id, session_id),
                ).fetchone()
                agent_id = first[0] if first else ""
                started_at = float(first[1]) if first else 0.0
                out.append(
                    PendingExec(
                        exec_id=exec_id,
                        session_id=session_id,
                        agent_id=agent_id,
                        started_at=started_at,
                    )
                )
            out.sort(key=lambda p: p.started_at)
            return out

        return await asyncio.to_thread(_read)

    async def find_all_pending(self) -> list[PendingExec]:
        """Every PENDING exec across the whole log, regardless of session.

        Done in one indexed pass: a sub-query picks the latest state per
        exec_id, then we join back to the first event for each
        still-PENDING id to read out the owner metadata.
        """

        def _read() -> list[PendingExec]:
            rows = self._conn.execute(
                """
                SELECT el.exec_id,
                       COALESCE(owner.session_id, '') AS session_id,
                       COALESCE(owner.agent_id, '')   AS agent_id,
                       owner.timestamp                AS started_at
                FROM execution_log el
                JOIN (
                    SELECT exec_id, MAX(rowid) AS last_rowid
                    FROM execution_log
                    GROUP BY exec_id
                ) latest ON latest.exec_id = el.exec_id AND latest.last_rowid = el.rowid
                LEFT JOIN (
                    SELECT exec_id, session_id, agent_id, timestamp,
                           ROW_NUMBER() OVER (PARTITION BY exec_id ORDER BY rowid) AS rn
                    FROM execution_log
                ) owner ON owner.exec_id = el.exec_id AND owner.rn = 1
                WHERE el.state = ?
                ORDER BY started_at ASC
                """,
                (ExecutionState.PENDING,),
            ).fetchall()
            return [
                PendingExec(
                    exec_id=exec_id,
                    session_id=session_id or "",
                    agent_id=agent_id or "",
                    started_at=float(started_at) if started_at is not None else 0.0,
                )
                for (exec_id, session_id, agent_id, started_at) in rows
            ]

        return await asyncio.to_thread(_read)

    async def find_pending_sessions(self) -> list[str]:
        """Distinct session_ids with any PENDING exec, in start-time order.

        Empty session_ids (root execs without an owner) are filtered
        out; daemons need a real handle to attach.
        """
        pending = await self.find_all_pending()
        seen: dict[str, None] = {}
        for p in pending:
            if not p.session_id:
                continue
            seen.setdefault(p.session_id, None)
        return list(seen.keys())

    async def resume_check(self, exec_id: str, agent_id: str) -> ExecutionEvent:
        history = await self.events(exec_id)
        return _check_resume(history, exec_id, agent_id)

    # -- lifecycle wrappers --------------------------------------------------

    async def start(
        self,
        exec_id: str,
        session_id: str,
        agent_id: str,
        inputs: Iterable[_Item] | None = None,
        *,
        parent_exec_id: str = "",
    ) -> None:
        await self.append(
            _event_for(
                exec_id,
                ExecutionState.PENDING,
                session_id=session_id,
                agent_id=agent_id,
                inputs=inputs,
                parent_exec_id=parent_exec_id,
            )
        )

    async def record_outputs(self, exec_id: str, outputs: Iterable[_Item]) -> None:
        await self.append(_event_for(exec_id, ExecutionState.PENDING, outputs=outputs))

    async def complete(self, exec_id: str) -> None:
        await self.append(_event_for(exec_id, ExecutionState.COMPLETED))

    async def fail(self, exec_id: str, error: str) -> None:
        await self.append(_event_for(exec_id, ExecutionState.FAILED, error=error))

    async def find_children(self, parent_exec_id: str) -> list[str]:
        """Return child exec_ids that name ``parent_exec_id`` as their parent.

        Uses the ``idx_execution_log_parent`` index for the lookup,
        ordered by the child's first-event rowid so the result mirrors
        spawn order.
        """
        if not parent_exec_id:
            return []

        def _read() -> list[str]:
            rows = self._conn.execute(
                "SELECT exec_id, MIN(rowid) AS first_rid "
                "FROM execution_log "
                "WHERE parent_exec_id = ? "
                "GROUP BY exec_id "
                "ORDER BY first_rid ASC",
                (parent_exec_id,),
            ).fetchall()
            return [row[0] for row in rows]

        return await asyncio.to_thread(_read)

    async def delete(self, exec_id: str) -> None:
        def _delete() -> None:
            with self._write_lock:
                self._conn.execute("DELETE FROM execution_log WHERE exec_id = ?", (exec_id,))

        async with self._async_lock:
            await asyncio.to_thread(_delete)

    async def close(self) -> None:
        def _close() -> None:
            with self._write_lock:
                self._conn.close()

        await asyncio.to_thread(_close)


# ---------------------------------------------------------------------------
# In-flight tracker
# ---------------------------------------------------------------------------


class InFlightTracker:
    """Single-writer guard for execution / session ids.

    Process-local. Distributed deployments need a real lock service
    (a row-level lease in the durable log, etcd, Redis, …). The
    interface is intentionally cheap to mock.

    :meth:`acquire` returns ``(was_in_flight, release)``:

    * ``was_in_flight`` — True if another writer already holds the id.
      The caller decides whether to reject or queue.
    * ``release`` — a zero-arg callable that frees the id. Safe to call
      multiple times; subsequent calls no-op.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: set[str] = set()

    def acquire(self, key: str):
        with self._lock:
            if key in self._held:
                return True, lambda: None
            self._held.add(key)

        released = False

        def _release() -> None:
            nonlocal released
            if released:
                return
            released = True
            with self._lock:
                self._held.discard(key)

        return False, _release

    def in_flight(self, key: str) -> bool:
        with self._lock:
            return key in self._held
