"""Persistent session records for bridge-based external-CLI invocations.

When a bridge (ClaudeBridge, CodexBridge, etc.) is invoked with a ``session_name``,
the :class:`SessionStore` persists the provider-native session id and the
working directory used, so a follow-up invocation with the same ``session_name``
resumes the provider session and reuses the workdir — the CLI sees its prior
conversation and filesystem state intact.

The store is SQLite-backed, located at ``<state_dir>/superpowers_sessions.db``.
Schema is one table, ``bridge_sessions``, keyed by ``(bridge, name)``.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from brain.config import get_state_dir

_DEFAULT_DB_FILENAME = "superpowers_sessions.db"


@dataclass
class SessionRecord:
    """Persisted handle to an external-CLI session.

    ``bridge`` — which bridge owns this session (``claude`` | ``codex`` | ``gemini``).
    ``name`` — user-supplied alias; unique within a bridge.
    ``session_id`` — provider-native id (e.g., Claude's ``--resume`` key); may be
    empty on the first turn (pre-creation) and filled in after the first run.
    ``work_dir`` — absolute path to the durable workdir for this session.
    ``metadata`` — free-form JSON payload (model, approval_mode, last cwd, etc.).
    """

    bridge: str
    name: str
    session_id: str = ""
    work_dir: str = ""
    created_at: float = 0.0
    last_used_at: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)


def _default_db_path() -> Path:
    return get_state_dir() / _DEFAULT_DB_FILENAME


def _row_to_record(row: sqlite3.Row) -> SessionRecord:
    try:
        meta = json.loads(row["metadata"] or "{}")
        if not isinstance(meta, dict):
            meta = {}
    except (json.JSONDecodeError, TypeError):
        meta = {}
    return SessionRecord(
        bridge=row["bridge"],
        name=row["name"],
        session_id=row["session_id"] or "",
        work_dir=row["work_dir"] or "",
        created_at=float(row["created_at"] or 0.0),
        last_used_at=float(row["last_used_at"] or 0.0),
        metadata=meta,
    )


class SessionStore:
    """SQLite-backed store for bridge session records.

    Safe to instantiate lazily; schema is created on first connection.
    """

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
                CREATE TABLE IF NOT EXISTS bridge_sessions (
                    bridge         TEXT NOT NULL,
                    name           TEXT NOT NULL,
                    session_id     TEXT NOT NULL DEFAULT '',
                    work_dir       TEXT NOT NULL DEFAULT '',
                    created_at     REAL NOT NULL DEFAULT 0,
                    last_used_at   REAL NOT NULL DEFAULT 0,
                    metadata       TEXT NOT NULL DEFAULT '{}',
                    PRIMARY KEY (bridge, name)
                )
                """
            )
            conn.commit()

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------

    def get(self, bridge: str, name: str) -> SessionRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM bridge_sessions WHERE bridge = ? AND name = ?",
                (bridge, name),
            ).fetchone()
        return _row_to_record(row) if row is not None else None

    def upsert(self, record: SessionRecord) -> SessionRecord:
        """Insert or update a session record.

        Timestamps default to ``time.time()`` when unset. Metadata is merged
        onto the stored record if one exists, not replaced — callers that
        want replacement should delete + insert.
        """
        now = time.time()
        existing = self.get(record.bridge, record.name)
        created_at = existing.created_at if existing else (record.created_at or now)
        merged_meta = dict(existing.metadata) if existing else {}
        merged_meta.update(record.metadata or {})
        session_id = record.session_id or (existing.session_id if existing else "")
        work_dir = record.work_dir or (existing.work_dir if existing else "")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO bridge_sessions (
                    bridge, name, session_id, work_dir,
                    created_at, last_used_at, metadata
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(bridge, name) DO UPDATE SET
                    session_id = excluded.session_id,
                    work_dir = excluded.work_dir,
                    last_used_at = excluded.last_used_at,
                    metadata = excluded.metadata
                """,
                (
                    record.bridge,
                    record.name,
                    session_id,
                    work_dir,
                    created_at,
                    now,
                    json.dumps(merged_meta, ensure_ascii=False),
                ),
            )
            conn.commit()
        return SessionRecord(
            bridge=record.bridge,
            name=record.name,
            session_id=session_id,
            work_dir=work_dir,
            created_at=created_at,
            last_used_at=now,
            metadata=merged_meta,
        )

    def touch(
        self,
        bridge: str,
        name: str,
        *,
        session_id: str | None = None,
        work_dir: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> SessionRecord:
        """Update ``last_used_at`` and optionally overwrite ``session_id`` / ``work_dir`` / merge metadata."""  # noqa: E501
        existing = self.get(bridge, name)
        if existing is None:
            existing = SessionRecord(bridge=bridge, name=name, created_at=time.time())
        if session_id is not None:
            existing.session_id = session_id
        if work_dir is not None:
            existing.work_dir = work_dir
        if metadata:
            merged = dict(existing.metadata)
            merged.update(metadata)
            existing.metadata = merged
        return self.upsert(existing)

    def delete(self, bridge: str, name: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM bridge_sessions WHERE bridge = ? AND name = ?",
                (bridge, name),
            )
            conn.commit()
        return cur.rowcount > 0

    def list(self, bridge: str | None = None) -> list[SessionRecord]:
        query = "SELECT * FROM bridge_sessions"
        params: tuple = ()
        if bridge is not None:
            query += " WHERE bridge = ?"
            params = (bridge,)
        query += " ORDER BY last_used_at DESC, name ASC"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [_row_to_record(r) for r in rows]

    def clear(self, bridge: str | None = None) -> int:
        query = "DELETE FROM bridge_sessions"
        params: tuple = ()
        if bridge is not None:
            query += " WHERE bridge = ?"
            params = (bridge,)
        with self._connect() as conn:
            cur = conn.execute(query, params)
            conn.commit()
        return cur.rowcount


# ---------------------------------------------------------------------------
# Workdir allocation
# ---------------------------------------------------------------------------

_WORKDIR_ROOT_ENV = "SB_SUPERPOWERS_WORKDIR_ROOT"


def default_workdir_root() -> Path:
    """Root directory under which bridge session workdirs are created.

    Override with the ``SB_SUPERPOWERS_WORKDIR_ROOT`` env var (useful for tests).
    """
    import os

    if env := os.environ.get(_WORKDIR_ROOT_ENV):
        return Path(env)
    return get_state_dir() / "superpowers_workdirs"


def allocate_workdir(bridge: str, session_name: str, *, root: Path | None = None) -> Path:
    """Return an existing or newly-created durable workdir for the given session.

    The path layout is ``<root>/<bridge>/<session_name>/``. It is stable for
    the lifetime of the session, so CLI subprocesses resumed into the same
    session see the same filesystem state.
    """
    base = root if root is not None else default_workdir_root()
    safe_name = _safe_path_component(session_name)
    workdir = base / bridge / safe_name
    workdir.mkdir(parents=True, exist_ok=True)
    return workdir


def _safe_path_component(name: str) -> str:
    """Sanitize a user-supplied session name for use as a directory name."""
    cleaned: list[str] = []
    for ch in name:
        if ch.isalnum() or ch in ("-", "_", "."):
            cleaned.append(ch)
        else:
            cleaned.append("_")
    result = "".join(cleaned).strip("._") or "session"
    return result[:64]
