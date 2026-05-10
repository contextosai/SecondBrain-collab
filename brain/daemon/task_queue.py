"""SQLite-backed local task queue drained by the SB daemon.

Generic over *what* gets queued — callers supply a ``kind`` string and an
arbitrary JSON ``payload``. Dispatch logic lives in worker classes, not
here; the queue only moves rows through the state machine:

::

    queued → claimed → running → completed | failed | cancelled

Atomic ``claim_next`` using a single ``UPDATE … WHERE status='queued' …``
handles concurrent claims even across processes (SQLite provides the lock).

Rows have an ``attempts`` counter so callers can implement retry limits,
and an ``available_at`` timestamp so callers can schedule work for the
future (e.g. ``retry after 30s``).
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from brain.config import get_state_dir

_DEFAULT_DB_FILENAME = "daemon_tasks.db"


class TaskStatus(str, Enum):
    QUEUED = "queued"
    CLAIMED = "claimed"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class TaskRecord:
    """A single queued task."""

    task_id: str
    kind: str
    status: TaskStatus = TaskStatus.QUEUED
    payload: dict[str, Any] = field(default_factory=dict)
    priority: int = 0  # higher runs first
    attempts: int = 0
    max_attempts: int = 3

    enqueued_at: float = 0.0
    available_at: float = 0.0  # not claim-eligible before this
    claimed_at: float | None = None
    completed_at: float | None = None

    claimed_by: str = ""
    last_error: str = ""
    result: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "kind": self.kind,
            "status": self.status.value,
            "payload": dict(self.payload),
            "priority": self.priority,
            "attempts": self.attempts,
            "max_attempts": self.max_attempts,
            "enqueued_at": self.enqueued_at,
            "available_at": self.available_at,
            "claimed_at": self.claimed_at,
            "completed_at": self.completed_at,
            "claimed_by": self.claimed_by,
            "last_error": self.last_error,
            "result": dict(self.result),
        }


def _default_db_path() -> Path:
    return get_state_dir() / _DEFAULT_DB_FILENAME


def _new_id() -> str:
    return f"t_{uuid.uuid4().hex[:12]}"


def _utc_ts() -> float:
    return datetime.now(timezone.utc).timestamp()


def _row_to_task(row: sqlite3.Row) -> TaskRecord:
    try:
        payload = json.loads(row["payload"] or "{}")
        if not isinstance(payload, dict):
            payload = {}
    except (json.JSONDecodeError, TypeError):
        payload = {}
    try:
        result = json.loads(row["result"] or "{}")
        if not isinstance(result, dict):
            result = {}
    except (json.JSONDecodeError, TypeError):
        result = {}
    return TaskRecord(
        task_id=row["task_id"],
        kind=row["kind"],
        status=TaskStatus(row["status"]),
        payload=payload,
        priority=int(row["priority"] or 0),
        attempts=int(row["attempts"] or 0),
        max_attempts=int(row["max_attempts"] or 3),
        enqueued_at=float(row["enqueued_at"] or 0.0),
        available_at=float(row["available_at"] or 0.0),
        claimed_at=float(row["claimed_at"]) if row["claimed_at"] is not None else None,
        completed_at=(float(row["completed_at"]) if row["completed_at"] is not None else None),
        claimed_by=row["claimed_by"] or "",
        last_error=row["last_error"] or "",
        result=result,
    )


class LocalTaskQueue:
    """SQLite-backed task queue."""

    def __init__(self, db_path: Path | None = None) -> None:
        self._db_path = Path(db_path) if db_path is not None else _default_db_path()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_schema()

    @property
    def db_path(self) -> Path:
        return self._db_path

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS daemon_tasks (
                    task_id         TEXT PRIMARY KEY,
                    kind            TEXT NOT NULL,
                    status          TEXT NOT NULL DEFAULT 'queued',
                    payload         TEXT NOT NULL DEFAULT '{}',
                    priority        INTEGER NOT NULL DEFAULT 0,
                    attempts        INTEGER NOT NULL DEFAULT 0,
                    max_attempts    INTEGER NOT NULL DEFAULT 3,
                    enqueued_at     REAL NOT NULL,
                    available_at    REAL NOT NULL DEFAULT 0,
                    claimed_at      REAL,
                    completed_at    REAL,
                    claimed_by      TEXT NOT NULL DEFAULT '',
                    last_error      TEXT NOT NULL DEFAULT '',
                    result          TEXT NOT NULL DEFAULT '{}'
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_daemon_tasks_queue "
                "ON daemon_tasks (status, available_at, priority DESC, enqueued_at)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_daemon_tasks_kind ON daemon_tasks (kind, status)"
            )
            conn.commit()

    # ------------------------------------------------------------------
    # write-side API
    # ------------------------------------------------------------------

    def enqueue(
        self,
        kind: str,
        payload: dict[str, Any] | None = None,
        *,
        priority: int = 0,
        max_attempts: int = 3,
        available_in_seconds: float = 0.0,
        task_id: str | None = None,
    ) -> TaskRecord:
        """Enqueue a new task.

        Args:
            kind: Short string tag used by workers to filter
                (e.g. ``"session.sweep"``, ``"meeting.extract"``).
            payload: Arbitrary JSON-serialisable dict.
            priority: Higher numbers claim first within the same kind.
            max_attempts: Maximum retries before we stop re-queueing.
            available_in_seconds: Defer availability (scheduled work /
                backoff retries).
            task_id: Optional explicit id; generated if not provided.
        """
        now = _utc_ts()
        record = TaskRecord(
            task_id=task_id or _new_id(),
            kind=kind,
            payload=payload or {},
            priority=priority,
            max_attempts=max_attempts,
            enqueued_at=now,
            available_at=now + max(0.0, available_in_seconds),
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO daemon_tasks (
                    task_id, kind, status, payload, priority, attempts, max_attempts,
                    enqueued_at, available_at, claimed_by, last_error, result
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    record.task_id,
                    record.kind,
                    record.status.value,
                    json.dumps(record.payload, ensure_ascii=False),
                    record.priority,
                    record.attempts,
                    record.max_attempts,
                    record.enqueued_at,
                    record.available_at,
                    record.claimed_by,
                    record.last_error,
                    json.dumps(record.result, ensure_ascii=False),
                ),
            )
            conn.commit()
        return record

    def claim_next(
        self,
        worker_id: str,
        *,
        kinds: list[str] | None = None,
    ) -> TaskRecord | None:
        """Atomically move one eligible task queued→claimed and return it.

        A task is "eligible" when ``status='queued'`` and ``available_at``
        has passed. Within eligible rows, higher ``priority`` wins, then
        older ``enqueued_at``.

        Returns None when the queue is empty.
        """
        now = _utc_ts()
        clauses = ["status = 'queued'", "available_at <= ?"]
        params: list = [now]
        if kinds:
            placeholders = ",".join("?" for _ in kinds)
            clauses.append(f"kind IN ({placeholders})")
            params.extend(kinds)
        where = " AND ".join(clauses)
        select_sql = (
            "SELECT task_id FROM daemon_tasks "
            f"WHERE {where} "
            "ORDER BY priority DESC, enqueued_at ASC "
            "LIMIT 1"
        )
        update_sql = (
            "UPDATE daemon_tasks "
            "SET status = 'claimed', claimed_at = ?, claimed_by = ?, "
            "attempts = attempts + 1 "
            "WHERE task_id = ? AND status = 'queued'"
        )
        with self._connect() as conn:
            # BEGIN IMMEDIATE upgrades the implicit deferred transaction to a
            # write lock so two processes can't both claim the same row.
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(select_sql, params).fetchone()
                if row is None:
                    conn.commit()
                    return None
                cur = conn.execute(update_sql, (now, worker_id, row["task_id"]))
                if cur.rowcount == 0:
                    # Lost the race — another claimer got it first
                    conn.commit()
                    return None
                claimed = conn.execute(
                    "SELECT * FROM daemon_tasks WHERE task_id = ?", (row["task_id"],)
                ).fetchone()
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return _row_to_task(claimed)

    def mark_running(self, task_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE daemon_tasks SET status='running' WHERE task_id=? AND status='claimed'",
                (task_id,),
            )
            conn.commit()
        return cur.rowcount > 0

    def complete(self, task_id: str, result: dict[str, Any] | None = None) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE daemon_tasks "
                "SET status='completed', completed_at=?, result=? "
                "WHERE task_id=? AND status IN ('claimed','running')",
                (_utc_ts(), json.dumps(result or {}, ensure_ascii=False), task_id),
            )
            conn.commit()
        return cur.rowcount > 0

    def fail(
        self,
        task_id: str,
        *,
        error: str,
        retry_in_seconds: float | None = None,
    ) -> tuple[bool, TaskStatus]:
        """Mark a task failed. If attempts < max_attempts and retry_in_seconds
        is provided, re-queue with a deferred ``available_at`` instead.

        Returns ``(updated, new_status)``.
        """
        now = _utc_ts()
        task = self.get(task_id)
        if task is None:
            return False, TaskStatus.FAILED

        if retry_in_seconds is not None and task.attempts < task.max_attempts:
            # Requeue
            with self._connect() as conn:
                cur = conn.execute(
                    "UPDATE daemon_tasks "
                    "SET status='queued', last_error=?, "
                    "    available_at=?, claimed_by='', claimed_at=NULL "
                    "WHERE task_id=? AND status IN ('claimed','running')",
                    (error, now + max(0.0, retry_in_seconds), task_id),
                )
                conn.commit()
            return cur.rowcount > 0, TaskStatus.QUEUED

        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE daemon_tasks "
                "SET status='failed', completed_at=?, last_error=? "
                "WHERE task_id=? AND status IN ('claimed','running')",
                (now, error, task_id),
            )
            conn.commit()
        return cur.rowcount > 0, TaskStatus.FAILED

    def cancel(self, task_id: str, *, reason: str = "") -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE daemon_tasks "
                "SET status='cancelled', completed_at=?, last_error=? "
                "WHERE task_id=? AND status IN ('queued','claimed','running')",
                (_utc_ts(), reason, task_id),
            )
            conn.commit()
        return cur.rowcount > 0

    # ------------------------------------------------------------------
    # read-side API
    # ------------------------------------------------------------------

    def get(self, task_id: str) -> TaskRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM daemon_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
        return _row_to_task(row) if row is not None else None

    def list(
        self,
        *,
        status: TaskStatus | None = None,
        kind: str | None = None,
        limit: int = 100,
    ) -> list[TaskRecord]:
        clauses: list[str] = []
        params: list = []
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        if kind is not None:
            clauses.append("kind = ?")
            params.append(kind)
        sql = "SELECT * FROM daemon_tasks"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY enqueued_at DESC LIMIT ?"
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_row_to_task(r) for r in rows]

    def counts(self) -> dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM daemon_tasks GROUP BY status"
            ).fetchall()
        out = {s.value: 0 for s in TaskStatus}
        for row in rows:
            out[row["status"]] = int(row["n"])
        return out

    def purge_completed(self, *, older_than_seconds: float = 86_400) -> int:
        """Delete terminal (completed/cancelled) rows older than a threshold."""
        cutoff = _utc_ts() - older_than_seconds
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM daemon_tasks "
                "WHERE status IN ('completed','cancelled') AND completed_at < ?",
                (cutoff,),
            )
            conn.commit()
        return cur.rowcount

    # ------------------------------------------------------------------
    # recovery
    # ------------------------------------------------------------------

    def reclaim_stuck(
        self,
        *,
        claimed_stale_seconds: float = 300.0,
    ) -> int:
        """Move tasks stuck in claimed/running back to queued.

        Covers workers that died before or after ``mark_running()`` but before a
        terminal completion call. Used at daemon startup and periodically.
        """
        cutoff = _utc_ts() - claimed_stale_seconds
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE daemon_tasks "
                "SET status='queued', claimed_by='', claimed_at=NULL "
                "WHERE status IN ('claimed','running') "
                "AND claimed_at IS NOT NULL AND claimed_at < ?",
                (cutoff,),
            )
            conn.commit()
        return cur.rowcount

    # For tests — clock injection
    _clock = staticmethod(_utc_ts)
