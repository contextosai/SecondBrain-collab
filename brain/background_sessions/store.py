"""SQLite persistence for background agent sessions."""

from __future__ import annotations

import json
import os
import signal
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, domain_migrations_dir, resolve_db_path
from brain.state.db import get_connection

from .models import (
    BackgroundSessionArtifact,
    BackgroundSessionCheckpoint,
    BackgroundSessionRecord,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def process_is_alive(pid: int | None) -> bool:
    if pid is None or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


class BackgroundSessionStore:
    """Read/write store for durable session and checkpoint state."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
        run_migrations(self.db_path, migrations_dir=domain_migrations_dir(StateDatabase.RUNTIME))

    def _emit_created_ws(self, record: BackgroundSessionRecord) -> None:
        _emit_session_ws(record, event_type="session.created")

    def create(self, record: BackgroundSessionRecord) -> BackgroundSessionRecord:
        now = _utc_now()
        stored = record.model_copy(
            update={"created_at": record.created_at or now, "updated_at": now}
        )
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO background_agent_sessions (
                    session_id, engine, runner_kind, status, title, goal, cwd,
                    provider, model, web_mode, top_k, agent_profile,
                    permission_mode, approval_mode, think_level, task_graph_id,
                    workspace_id, approval_request_id, process_id, attempt_count,
                    max_retries, expires_at, parent_session_id, branch_source_event_id,
                    branch_resume_cursor, last_heartbeat_at,
                    last_error, last_output, metadata_json, created_at, updated_at,
                    started_at, ended_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,  # noqa: E501
                (
                    stored.session_id,
                    stored.engine,
                    stored.runner_kind,
                    stored.status,
                    stored.title,
                    stored.goal,
                    stored.cwd,
                    stored.provider,
                    stored.model,
                    stored.web_mode,
                    stored.top_k,
                    stored.agent_profile,
                    stored.permission_mode,
                    stored.approval_mode,
                    stored.think_level,
                    stored.task_graph_id,
                    stored.workspace_id,
                    stored.approval_request_id,
                    stored.process_id,
                    stored.attempt_count,
                    stored.max_retries,
                    stored.expires_at,
                    stored.parent_session_id,
                    stored.branch_source_event_id,
                    stored.branch_resume_cursor,
                    stored.last_heartbeat_at,
                    stored.last_error,
                    stored.last_output,
                    json.dumps(stored.metadata, ensure_ascii=True, sort_keys=True),
                    stored.created_at,
                    stored.updated_at,
                    stored.started_at,
                    stored.ended_at,
                ),
            )
        self._emit_created_ws(stored)
        return stored

    def get(self, session_id: str) -> BackgroundSessionRecord | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM background_agent_sessions WHERE session_id = ? LIMIT 1",
                (session_id,),
            ).fetchone()
        return _row_to_record(row) if row is not None else None

    def list(
        self,
        *,
        status: str | None = None,
        limit: int = 100,
    ) -> list[BackgroundSessionRecord]:
        query = "SELECT * FROM background_agent_sessions"
        params: list[Any] = []
        if status:
            query += " WHERE status = ?"
            params.append(status)
        query += " ORDER BY updated_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(query, tuple(params)).fetchall()
        return [_row_to_record(row) for row in rows]

    def update(self, session_id: str, **fields: Any) -> BackgroundSessionRecord:
        current = self.get(session_id)
        if current is None:
            raise KeyError(f"Unknown background session: {session_id}")
        merged = current.model_copy(
            update={**fields, "updated_at": _utc_now()},
        )
        status_changed = current.status != merged.status
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE background_agent_sessions
                SET engine = ?, runner_kind = ?, status = ?, title = ?, goal = ?, cwd = ?,
                    provider = ?, model = ?, web_mode = ?, top_k = ?, agent_profile = ?,
                    permission_mode = ?, approval_mode = ?, think_level = ?, task_graph_id = ?,
                    workspace_id = ?, approval_request_id = ?, process_id = ?,
                    attempt_count = ?, max_retries = ?, expires_at = ?,
                    parent_session_id = ?, branch_source_event_id = ?,
                    branch_resume_cursor = ?, last_heartbeat_at = ?,
                    last_error = ?, last_output = ?, metadata_json = ?, updated_at = ?,
                    started_at = ?, ended_at = ?
                WHERE session_id = ?
                """,
                (
                    merged.engine,
                    merged.runner_kind,
                    merged.status,
                    merged.title,
                    merged.goal,
                    merged.cwd,
                    merged.provider,
                    merged.model,
                    merged.web_mode,
                    merged.top_k,
                    merged.agent_profile,
                    merged.permission_mode,
                    merged.approval_mode,
                    merged.think_level,
                    merged.task_graph_id,
                    merged.workspace_id,
                    merged.approval_request_id,
                    merged.process_id,
                    merged.attempt_count,
                    merged.max_retries,
                    merged.expires_at,
                    merged.parent_session_id,
                    merged.branch_source_event_id,
                    merged.branch_resume_cursor,
                    merged.last_heartbeat_at,
                    merged.last_error,
                    merged.last_output,
                    json.dumps(merged.metadata, ensure_ascii=True, sort_keys=True),
                    merged.updated_at,
                    merged.started_at,
                    merged.ended_at,
                    session_id,
                ),
            )
        if status_changed:
            _emit_session_ws(merged)
        return merged

    def touch_heartbeat(
        self, session_id: str, *, process_id: int | None = None
    ) -> BackgroundSessionRecord:
        now = _utc_now()
        patch: dict[str, Any] = {"last_heartbeat_at": now}
        if process_id is not None:
            patch["process_id"] = process_id
        return self.update(session_id, **patch)

    def next_checkpoint_sequence(self, session_id: str) -> int:
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT COALESCE(MAX(sequence), 0)
                FROM background_agent_checkpoints
                WHERE session_id = ?
                """,
                (session_id,),
            ).fetchone()
        return int((row[0] if row else 0) or 0) + 1

    def add_checkpoint(
        self, checkpoint: BackgroundSessionCheckpoint
    ) -> BackgroundSessionCheckpoint:
        with get_connection(self.db_path) as conn:
            cursor = conn.execute(
                """
                INSERT INTO background_agent_checkpoints (
                    session_id, sequence, checkpoint_type, status, summary_text,
                    context_json, engine_payload_json, resume_cursor, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    checkpoint.session_id,
                    checkpoint.sequence,
                    checkpoint.checkpoint_type,
                    checkpoint.status,
                    checkpoint.summary_text,
                    json.dumps(checkpoint.context, ensure_ascii=True, sort_keys=True),
                    json.dumps(checkpoint.engine_payload, ensure_ascii=True, sort_keys=True),
                    checkpoint.resume_cursor,
                    checkpoint.created_at,
                ),
            )
        return checkpoint.model_copy(update={"checkpoint_id": int(cursor.lastrowid or 0)})

    def list_checkpoints(
        self, session_id: str, *, limit: int = 100
    ) -> list[BackgroundSessionCheckpoint]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT * FROM background_agent_checkpoints
                WHERE session_id = ?
                ORDER BY sequence DESC
                LIMIT ?
                """,
                (session_id, max(1, int(limit))),
            ).fetchall()
        return [_row_to_checkpoint(row) for row in rows]

    def latest_checkpoint(self, session_id: str) -> BackgroundSessionCheckpoint | None:
        rows = self.list_checkpoints(session_id, limit=1)
        return rows[0] if rows else None

    def add_artifact(self, artifact: BackgroundSessionArtifact) -> BackgroundSessionArtifact:
        stored = artifact.model_copy(update={"created_at": artifact.created_at or _utc_now()})
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO background_agent_artifacts (
                    artifact_id, session_id, artifact_type, title, uri, media_type,
                    role, metadata_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id, artifact_type, uri) DO UPDATE SET
                    title = excluded.title,
                    media_type = excluded.media_type,
                    role = excluded.role,
                    metadata_json = excluded.metadata_json,
                    created_at = excluded.created_at
                """,
                (
                    stored.artifact_id,
                    stored.session_id,
                    stored.artifact_type,
                    stored.title,
                    stored.uri,
                    stored.media_type,
                    stored.role,
                    json.dumps(stored.metadata, ensure_ascii=True, sort_keys=True),
                    stored.created_at,
                ),
            )
        return stored

    def list_artifacts(
        self, session_id: str, *, limit: int = 100
    ) -> list[BackgroundSessionArtifact]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT * FROM background_agent_artifacts
                WHERE session_id = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (session_id, max(1, int(limit))),
            ).fetchall()
        return [_row_to_artifact(row) for row in rows]

    def pause(self, session_id: str) -> BackgroundSessionRecord:
        record = self.get(session_id)
        if record is None:
            raise KeyError(f"Unknown background session: {session_id}")
        if process_is_alive(record.process_id):
            try:
                os.kill(int(record.process_id), signal.SIGTERM)
            except OSError:
                pass
        return self.update(session_id, status="paused", process_id=None)

    def cancel(self, session_id: str) -> BackgroundSessionRecord:
        record = self.get(session_id)
        if record is None:
            raise KeyError(f"Unknown background session: {session_id}")
        if process_is_alive(record.process_id):
            try:
                os.kill(int(record.process_id), signal.SIGTERM)
            except OSError:
                pass
        return self.update(
            session_id,
            status="cancelled",
            ended_at=_utc_now(),
            process_id=None,
        )


def _row_to_record(row: sqlite3.Row) -> BackgroundSessionRecord:
    return BackgroundSessionRecord(
        session_id=str(row["session_id"]),
        engine=str(row["engine"]),
        runner_kind=str(row["runner_kind"] or "chat"),
        status=str(row["status"]),
        title=str(row["title"] or ""),
        goal=str(row["goal"] or ""),
        cwd=str(row["cwd"]) if row["cwd"] else None,
        provider=str(row["provider"] or ""),
        model=str(row["model"] or ""),
        web_mode=str(row["web_mode"] or "auto"),
        top_k=int(row["top_k"] or 8),
        agent_profile=str(row["agent_profile"] or ""),
        permission_mode=str(row["permission_mode"] or ""),
        approval_mode=str(row["approval_mode"] or ""),
        think_level=str(row["think_level"] or ""),
        task_graph_id=str(row["task_graph_id"]) if row["task_graph_id"] else None,
        workspace_id=str(row["workspace_id"]) if row["workspace_id"] else None,
        approval_request_id=str(row["approval_request_id"]) if row["approval_request_id"] else None,
        process_id=int(row["process_id"]) if row["process_id"] is not None else None,
        last_heartbeat_at=str(row["last_heartbeat_at"]) if row["last_heartbeat_at"] else None,
        last_error=str(row["last_error"] or ""),
        last_output=str(row["last_output"] or ""),
        metadata=json.loads(row["metadata_json"] or "{}"),
        attempt_count=int(row["attempt_count"] or 0),
        max_retries=int(row["max_retries"] or 0),
        expires_at=str(row["expires_at"]) if row["expires_at"] else None,
        parent_session_id=str(row["parent_session_id"]) if row["parent_session_id"] else None,
        branch_source_event_id=(
            int(row["branch_source_event_id"])
            if row["branch_source_event_id"] is not None
            else None
        ),
        branch_resume_cursor=(
            str(row["branch_resume_cursor"]) if row["branch_resume_cursor"] else None
        ),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        started_at=str(row["started_at"]) if row["started_at"] else None,
        ended_at=str(row["ended_at"]) if row["ended_at"] else None,
    )


def _row_to_artifact(row: sqlite3.Row) -> BackgroundSessionArtifact:
    return BackgroundSessionArtifact(
        artifact_id=str(row["artifact_id"]),
        session_id=str(row["session_id"]),
        artifact_type=str(row["artifact_type"]),
        title=str(row["title"] or ""),
        uri=str(row["uri"]),
        media_type=str(row["media_type"] or ""),
        role=str(row["role"] or ""),
        metadata=json.loads(row["metadata_json"] or "{}"),
        created_at=str(row["created_at"]),
    )


def _row_to_checkpoint(row: sqlite3.Row) -> BackgroundSessionCheckpoint:
    return BackgroundSessionCheckpoint(
        checkpoint_id=int(row["checkpoint_id"]),
        session_id=str(row["session_id"]),
        sequence=int(row["sequence"]),
        checkpoint_type=str(row["checkpoint_type"] or "state"),
        status=str(row["status"] or ""),
        summary_text=str(row["summary_text"] or ""),
        context=json.loads(row["context_json"] or "{}"),
        engine_payload=json.loads(row["engine_payload_json"] or "{}"),
        resume_cursor=str(row["resume_cursor"]) if row["resume_cursor"] else None,
        created_at=str(row["created_at"]),
    )


# ---------------------------------------------------------------------------
# WS broadcast helpers — best-effort, never raise
# ---------------------------------------------------------------------------


def _emit_session_ws(
    record: BackgroundSessionRecord,
    *,
    event_type: str | None = None,
) -> None:
    try:
        from brain.serve.ws_hub import emit as hub_emit

        chosen = event_type or _status_to_event_type(record.status)
        hub_emit(
            chosen,
            {
                "session_id": record.session_id,
                "status": record.status,
                "engine": record.engine,
                "goal": record.goal[:200] if record.goal else "",
                "title": record.title,
                "updated_at": record.updated_at,
            },
        )
    except Exception:
        pass


def _status_to_event_type(status: str) -> str:
    mapping = {
        "completed": "session.completed",
        "failed": "session.failed",
        "cancelled": "session.failed",
    }
    return mapping.get(status, "session.status")
