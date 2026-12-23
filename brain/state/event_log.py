"""SQLite event log for append-only audit trail."""

import json
import sqlite3
from datetime import datetime, date, timezone
from pathlib import Path
from typing import Any, Optional
from uuid import uuid4

from brain.state.db import get_connection, get_write_queue, WriteQueue
from brain.db.topology import StateDatabase, resolve_db_path

__all__ = ["EventLog"]


class DateTimeEncoder(json.JSONEncoder):
    """JSON encoder that handles datetime and date objects."""

    def default(self, obj: Any) -> Any:
        if isinstance(obj, (datetime, date)):
            return obj.isoformat()
        return super().default(obj)


def _json_dumps(obj: Any) -> str:
    """JSON dumps with datetime support."""
    return json.dumps(obj, cls=DateTimeEncoder)


class EventLog:
    """
    Append-only event log stored in SQLite.

    Uses a write queue for thread-safe concurrent writes from
    subagents and lanes. Reads use direct connections with WAL mode.
    """

    def __init__(self, db_path: Optional[Path] = None, use_write_queue: bool = True):
        self.db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._use_write_queue = use_write_queue
        self._write_queue: Optional[WriteQueue] = None
        self._events_has_trace_id = False
        self._events_has_metadata_json = False
        self._tool_calls_has_trace_id = False
        self._tool_calls_has_metadata_json = False
        self._init_db()
        self._refresh_schema_capabilities()

    def _get_write_queue(self) -> WriteQueue:
        """Get or create the write queue."""
        if self._write_queue is None:
            self._write_queue = get_write_queue(self.db_path)
        return self._write_queue

    def _get_read_connection(self) -> sqlite3.Connection:
        """Get a read-only connection (safe for concurrent reads with WAL)."""
        return get_connection(self.db_path, wal_mode=True)

    def _execute_write(self, sql: str, params: tuple = ()) -> int:
        """Execute a write operation, using queue if enabled."""
        if self._use_write_queue:
            result = self._get_write_queue().execute_sync(sql, params)
            return result if result is not None else 0
        else:
            with get_connection(self.db_path) as conn:
                cursor = conn.execute(sql, params)
                conn.commit()
                return cursor.lastrowid or 0

    def _init_db(self):
        """Initialize database using migrations."""
        from .migrator import run_migrations

        run_migrations(self.db_path)

    def _refresh_schema_capabilities(self) -> None:
        self._events_has_trace_id = self._has_column("events", "trace_id")
        self._events_has_metadata_json = self._has_column("events", "metadata_json")
        self._tool_calls_has_trace_id = self._has_column("tool_calls", "trace_id")
        self._tool_calls_has_metadata_json = self._has_column("tool_calls", "metadata_json")

    def _has_column(self, table_name: str, column_name: str) -> bool:
        with self._get_read_connection() as conn:
            rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        return any(str(row[1]) == column_name for row in rows)

    def log_ingest(
        self, path: str, doc_type: str, chunk_count: int, metadata: Optional[dict] = None
    ) -> int:
        """Log an ingest event."""
        row_id = self._execute_write(
            """
            INSERT INTO ingests (timestamp, path, doc_type, chunk_count, metadata)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                datetime.now(timezone.utc).isoformat(),
                str(path),
                doc_type,
                chunk_count,
                _json_dumps(metadata) if metadata else None,
            ),
        )
        self.log_event(
            event_type="ingest",
            actor="user",
            inputs={"path": str(path), "doc_type": doc_type},
            outputs={"chunk_count": chunk_count},
            artifacts=[str(path)],
            status="completed",
            latency_ms=0,
        )
        return row_id

    def log_action(
        self,
        action_type: str,
        description: str,
        input_data: Optional[dict] = None,
        output_data: Optional[dict] = None,
        status: str = "completed",
    ) -> int:
        """Log an action event."""
        row_id = self._execute_write(
            """
            INSERT INTO actions (timestamp, action_type, description, input_data, output_data, status)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                datetime.now(timezone.utc).isoformat(),
                action_type,
                description,
                json.dumps(input_data) if input_data else None,
                json.dumps(output_data) if output_data else None,
                status,
            ),
        )
        self.log_event(
            event_type=f"action:{action_type}",
            actor="user",
            inputs=input_data or {},
            outputs=output_data or {},
            status=status,
            latency_ms=0,
        )
        return row_id

    def log_answer(
        self,
        question: str,
        answer: str,
        sources: Optional[list[str]] = None,
        context_pack: Optional[dict] = None,
    ) -> int:
        """Log a Q&A event."""
        row_id = self._execute_write(
            """
            INSERT INTO answers (timestamp, question, answer, sources, context_pack)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                datetime.now(timezone.utc).isoformat(),
                question,
                answer,
                json.dumps(sources) if sources else None,
                json.dumps(context_pack) if context_pack else None,
            ),
        )
        self.log_event(
            event_type="answer",
            actor="assistant",
            inputs={"question": question},
            outputs={"answer": answer, "sources": sources or []},
            status="completed",
            latency_ms=0,
        )
        return row_id

    def get_recent_ingests(self, limit: int = 10) -> list[dict]:
        """Get recent ingest events."""
        with self._get_read_connection() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM ingests ORDER BY timestamp DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(row) for row in rows]

    def get_ingests_of(self, path: str) -> list[dict]:
        """Get every recorded ingest of one file, oldest first."""
        with self._get_read_connection() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM ingests WHERE path = ? ORDER BY id", (path,)
            ).fetchall()
            return [dict(row) for row in rows]

    def get_recent_actions(self, limit: int = 10) -> list[dict]:
        """Get recent action events."""
        with self._get_read_connection() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM actions ORDER BY timestamp DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(row) for row in rows]

    def get_recent_answers(self, limit: int = 10) -> list[dict]:
        """Get recent answer events."""
        with self._get_read_connection() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM answers ORDER BY timestamp DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(row) for row in rows]

    def log_chat_session(
        self,
        session_id: str,
        provider: str,
        model: str,
        web_mode: str,
        title: str = "",
    ) -> None:
        """Create or update chat session metadata."""
        now = datetime.now(timezone.utc).isoformat()
        self._execute_write(
            """
            INSERT INTO chat_sessions (session_id, created_at, provider, model, web_mode, title, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                provider=excluded.provider,
                model=excluded.model,
                web_mode=excluded.web_mode,
                title=COALESCE(excluded.title, chat_sessions.title),
                updated_at=excluded.updated_at
            """,
            (session_id, now, provider, model, web_mode, title, now),
        )

    def update_chat_session_web_mode(self, session_id: str, web_mode: str) -> None:
        """Update a chat session's web mode."""
        self._execute_write(
            "UPDATE chat_sessions SET web_mode=?, updated_at=? WHERE session_id=?",
            (web_mode, datetime.now(timezone.utc).isoformat(), session_id),
        )

    def update_chat_session_title(self, session_id: str, title: str) -> None:
        """Update a chat session's title."""
        self._execute_write(
            "UPDATE chat_sessions SET title=?, updated_at=? WHERE session_id=?",
            (title, datetime.now(timezone.utc).isoformat(), session_id),
        )

    def log_chat_message(
        self,
        session_id: str,
        role: str,
        content: str,
        tokens_estimate: Optional[int] = None,
        metadata: Optional[dict] = None,
        *,
        redact: bool = False,
    ) -> int:
        """Log a chat message.

        When *redact* is True, PII patterns (emails, phones, SSNs, API keys)
        are replaced with ``[REDACTED]`` before persistence.
        """
        stored_content = content
        if redact:
            from brain.security.redaction import redact_text

            stored_content = redact_text(content)
        return self._execute_write(
            """
            INSERT INTO chat_messages (session_id, role, content, created_at, tokens_estimate, metadata)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                session_id,
                role,
                stored_content,
                datetime.now(timezone.utc).isoformat(),
                tokens_estimate,
                json.dumps(metadata) if metadata else None,
            ),
        )

    def log_tool_call(
        self,
        session_id: str,
        tool_name: str,
        tool_args_json: str,
        tool_result_json: str,
        status: str,
        latency_ms: int,
        trace_id: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
        tool_call_id: Optional[str] = None,
    ) -> int:
        """Log a chat tool invocation."""
        now = datetime.now(timezone.utc).isoformat()
        row_id = 0
        if self._tool_calls_has_trace_id and self._tool_calls_has_metadata_json:
            row_id = self._execute_write(
                """
                INSERT INTO tool_calls (
                    session_id,
                    tool_name,
                    tool_args_json,
                    tool_result_json,
                    status,
                    latency_ms,
                    created_at,
                    trace_id,
                    metadata_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    tool_name,
                    tool_args_json,
                    tool_result_json,
                    status,
                    latency_ms,
                    now,
                    trace_id if self._tool_calls_has_trace_id else None,
                    _json_dumps(metadata)
                    if (metadata is not None and self._tool_calls_has_metadata_json)
                    else None,
                ),
            )
        elif self._tool_calls_has_trace_id:
            row_id = self._execute_write(
                """
                INSERT INTO tool_calls (
                    session_id,
                    tool_name,
                    tool_args_json,
                    tool_result_json,
                    status,
                    latency_ms,
                    created_at,
                    trace_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    tool_name,
                    tool_args_json,
                    tool_result_json,
                    status,
                    latency_ms,
                    now,
                    trace_id,
                ),
            )
        elif self._tool_calls_has_metadata_json:
            row_id = self._execute_write(
                """
                INSERT INTO tool_calls (
                    session_id,
                    tool_name,
                    tool_args_json,
                    tool_result_json,
                    status,
                    latency_ms,
                    created_at,
                    metadata_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    tool_name,
                    tool_args_json,
                    tool_result_json,
                    status,
                    latency_ms,
                    now,
                    _json_dumps(metadata) if metadata is not None else None,
                ),
            )
        else:
            row_id = self._execute_write(
                """
            INSERT INTO tool_calls (
                session_id,
                tool_name,
                tool_args_json,
                tool_result_json,
                status,
                latency_ms,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    session_id,
                    tool_name,
                    tool_args_json,
                    tool_result_json,
                    status,
                    latency_ms,
                    now,
                ),
            )
        self._emit_tool_observation(
            session_id=session_id,
            tool_name=tool_name,
            tool_args_json=tool_args_json,
            tool_result_json=tool_result_json,
            status=status,
            latency_ms=latency_ms,
            created_at=now,
            trace_id=trace_id,
            metadata=metadata,
            tool_call_id=tool_call_id,
            legacy_row_id=row_id,
        )
        return row_id

    def get_chat_session(self, session_id: str) -> Optional[dict]:
        """Get a chat session by ID."""
        with self._get_read_connection() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT session_id, created_at, provider, model, web_mode, title,
                       message_count, updated_at
                FROM chat_sessions
                WHERE session_id = ?
                """,
                (session_id,),
            ).fetchone()
            return dict(row) if row else None

    def list_chat_sessions(self, limit: int = 50) -> list[dict]:
        """List chat sessions ordered by last update."""
        with self._get_read_connection() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT session_id, created_at, provider, model, web_mode, title,
                       message_count, updated_at
                FROM chat_sessions
                ORDER BY COALESCE(updated_at, created_at) DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]

    def get_chat_messages(self, session_id: str) -> list[dict]:
        """Get ordered messages for a chat session."""
        with self._get_read_connection() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT id, session_id, role, content, created_at, tokens_estimate, metadata
                FROM chat_messages
                WHERE session_id = ?
                ORDER BY id ASC
                """,
                (session_id,),
            ).fetchall()
            return [dict(row) for row in rows]

    def purge_older_than(self, days: int) -> dict[str, int]:
        """Delete events and chat messages older than *days*; return rows removed.

        The deletion path for harness-audit control #14 (retention / purpose
        limitation). ``days <= 0`` is a no-op (retention disabled). Timestamps are
        ISO-8601, so a lexicographic ``<`` compares correctly.
        """
        if days <= 0:
            return {"events": 0, "chat_messages": 0}
        from datetime import timedelta

        cutoff = (datetime.now(timezone.utc) - timedelta(days=int(days))).isoformat()
        removed: dict[str, int] = {}
        with get_connection(self.db_path) as conn:
            removed["events"] = conn.execute("DELETE FROM events WHERE ts < ?", (cutoff,)).rowcount
            removed["chat_messages"] = conn.execute(
                "DELETE FROM chat_messages WHERE created_at < ?", (cutoff,)
            ).rowcount
            conn.commit()
        return removed

    def log_event(
        self,
        event_type: str,
        actor: str,
        session_id: Optional[str] = None,
        inputs: Optional[dict[str, Any]] = None,
        outputs: Optional[dict[str, Any]] = None,
        artifacts: Optional[list[str]] = None,
        status: str = "completed",
        latency_ms: int = 0,
        trace_id: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> str:
        """Log a canonical append-only event entry.

        If ``trace_id`` is not supplied, falls back to the ambient request
        trace_id from the ContextVar set by ``TraceIdMiddleware`` — so
        events emitted at any depth automatically carry the same id, and
        ``grep '"trace_id":"traj_X"'`` finds both log lines and event rows.
        """
        if trace_id is None:
            try:
                from brain.serve.logging_setup import current_trace_id

                trace_id = current_trace_id()
            except Exception:  # noqa: BLE001 — never block event logging on optional helper
                pass
        event_id = f"evt_{uuid4().hex}"
        now = datetime.now(timezone.utc).isoformat()
        if self._events_has_trace_id and self._events_has_metadata_json:
            self._execute_write(
                """
                INSERT INTO events (
                    event_id, ts, event_type, actor, session_id,
                    inputs_json, outputs_json, artifacts_json, status, latency_ms,
                    trace_id, metadata_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    now,
                    event_type,
                    actor,
                    session_id,
                    _json_dumps(inputs) if inputs is not None else None,
                    _json_dumps(outputs) if outputs is not None else None,
                    _json_dumps(artifacts or []),
                    status,
                    latency_ms,
                    trace_id if self._events_has_trace_id else None,
                    _json_dumps(metadata)
                    if (metadata is not None and self._events_has_metadata_json)
                    else None,
                ),
            )
        elif self._events_has_trace_id:
            self._execute_write(
                """
                INSERT INTO events (
                    event_id, ts, event_type, actor, session_id,
                    inputs_json, outputs_json, artifacts_json, status, latency_ms,
                    trace_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    now,
                    event_type,
                    actor,
                    session_id,
                    _json_dumps(inputs) if inputs is not None else None,
                    _json_dumps(outputs) if outputs is not None else None,
                    _json_dumps(artifacts or []),
                    status,
                    latency_ms,
                    trace_id,
                ),
            )
        elif self._events_has_metadata_json:
            self._execute_write(
                """
                INSERT INTO events (
                    event_id, ts, event_type, actor, session_id,
                    inputs_json, outputs_json, artifacts_json, status, latency_ms,
                    metadata_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    now,
                    event_type,
                    actor,
                    session_id,
                    _json_dumps(inputs) if inputs is not None else None,
                    _json_dumps(outputs) if outputs is not None else None,
                    _json_dumps(artifacts or []),
                    status,
                    latency_ms,
                    _json_dumps(metadata) if metadata is not None else None,
                ),
            )
        else:
            self._execute_write(
                """
                INSERT INTO events (
                    event_id, ts, event_type, actor, session_id,
                    inputs_json, outputs_json, artifacts_json, status, latency_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    now,
                    event_type,
                    actor,
                    session_id,
                    _json_dumps(inputs) if inputs is not None else None,
                    _json_dumps(outputs) if outputs is not None else None,
                    _json_dumps(artifacts or []),
                    status,
                    latency_ms,
                ),
            )
        self._emit_runtime_observation(
            event_type=event_type,
            status=status,
            session_id=session_id,
            trace_id=trace_id,
            occurred_at=now,
            payload={
                "actor": actor,
                "inputs": dict(inputs or {}),
                "outputs": dict(outputs or {}),
                "artifacts": list(artifacts or []),
                "metadata": dict(metadata or {}),
                "event_id": event_id,
            },
            metrics={"latency_ms": latency_ms},
        )
        return event_id

    def _emit_runtime_observation(
        self,
        *,
        event_type: str,
        status: str,
        session_id: Optional[str],
        trace_id: Optional[str],
        occurred_at: str,
        payload: dict[str, Any],
        metrics: dict[str, Any] | None = None,
    ) -> None:
        try:
            from brain.obs.runtime_observations import RuntimeObservationStore

            RuntimeObservationStore(self.db_path).emit_event(
                surface="runtime_event_log",
                event_type=event_type,
                status=status,
                session_id=str(session_id or ""),
                trace_id=str(trace_id or ""),
                occurred_at=occurred_at,
                payload=payload,
                metrics=metrics,
            )
        except Exception:
            return

    def _emit_tool_observation(
        self,
        *,
        session_id: str,
        tool_name: str,
        tool_args_json: str,
        tool_result_json: str,
        status: str,
        latency_ms: int,
        created_at: str,
        trace_id: Optional[str],
        metadata: Optional[dict[str, Any]],
        tool_call_id: Optional[str],
        legacy_row_id: int,
    ) -> None:
        try:
            from brain.obs.runtime_observations import RuntimeObservationStore

            RuntimeObservationStore(self.db_path).emit_event(
                surface="runtime_tool_log",
                event_type="tool.recorded",
                status=status,
                session_id=session_id,
                trace_id=str(trace_id or ""),
                occurred_at=created_at,
                payload={
                    "tool_name": tool_name,
                    "tool_call_id": str(tool_call_id or ""),
                    "arguments": json.loads(tool_args_json) if tool_args_json else {},
                    "result": json.loads(tool_result_json) if tool_result_json else {},
                    "legacy_row_id": int(legacy_row_id or 0),
                    "metadata": dict(metadata or {}),
                },
                metrics={"latency_ms": latency_ms},
            )
        except Exception:
            return

    def get_recent_events(self, limit: int = 25, event_type: Optional[str] = None) -> list[dict]:
        """Return recent canonical events."""
        return self.list_events(limit=limit, event_type=event_type)

    def list_events(
        self,
        *,
        limit: int = 25,
        event_type: Optional[str] = None,
        session_id: Optional[str] = None,
        status: Optional[str] = None,
        trace_id: Optional[str] = None,
    ) -> list[dict]:
        """Return canonical events with optional filters."""
        with self._get_read_connection() as conn:
            conn.row_factory = sqlite3.Row
            clauses: list[str] = []
            params: list[Any] = []
            if event_type:
                clauses.append("event_type = ?")
                params.append(event_type)
            if session_id:
                clauses.append("session_id = ?")
                params.append(session_id)
            if status:
                clauses.append("status = ?")
                params.append(status)
            if trace_id and self._events_has_trace_id:
                clauses.append("trace_id = ?")
                params.append(trace_id)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            params.append(max(1, int(limit)))
            rows = conn.execute(
                f"SELECT * FROM events {where} ORDER BY ts DESC LIMIT ?",
                tuple(params),
            ).fetchall()
            return [dict(row) for row in rows]

    def list_tool_calls(
        self,
        *,
        limit: int = 50,
        session_id: Optional[str] = None,
        trace_id: Optional[str] = None,
        tool_name: Optional[str] = None,
        status: Optional[str] = None,
    ) -> list[dict]:
        """Return tool-call rows with optional session/trace filters."""
        with self._get_read_connection() as conn:
            conn.row_factory = sqlite3.Row
            selected_columns = [
                "id",
                "session_id",
                "tool_name",
                "tool_args_json",
                "tool_result_json",
                "status",
                "latency_ms",
                "created_at",
            ]
            if self._tool_calls_has_trace_id:
                selected_columns.append("trace_id")
            if self._tool_calls_has_metadata_json:
                selected_columns.append("metadata_json")

            clauses: list[str] = []
            params: list[Any] = []
            if session_id:
                clauses.append("session_id = ?")
                params.append(session_id)
            if trace_id:
                if not self._tool_calls_has_trace_id:
                    return []
                clauses.append("trace_id = ?")
                params.append(trace_id)
            if tool_name:
                clauses.append("tool_name = ?")
                params.append(tool_name)
            if status:
                clauses.append("status = ?")
                params.append(status)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            params.append(max(1, int(limit)))
            rows = conn.execute(
                f"""
                SELECT {", ".join(selected_columns)}
                FROM tool_calls
                {where}
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
            return [dict(row) for row in rows]

    def list_event_trace_ids(
        self,
        *,
        limit: int = 200,
        event_type: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> list[dict]:
        """Aggregate recent trace ids from canonical events."""
        if not self._events_has_trace_id:
            return []
        with self._get_read_connection() as conn:
            conn.row_factory = sqlite3.Row
            clauses = ["trace_id IS NOT NULL", "trace_id != ''"]
            params: list[Any] = []
            if event_type:
                clauses.append("event_type = ?")
                params.append(event_type)
            if session_id:
                clauses.append("session_id = ?")
                params.append(session_id)
            where = f"WHERE {' AND '.join(clauses)}"
            params.append(max(1, int(limit)))
            rows = conn.execute(
                f"""
                SELECT trace_id, COUNT(*) AS event_count, MAX(ts) AS last_ts
                FROM events
                {where}
                GROUP BY trace_id
                ORDER BY last_ts DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
            return [dict(row) for row in rows]

    def list_tool_call_trace_ids(
        self,
        *,
        limit: int = 200,
        session_id: Optional[str] = None,
        tool_name: Optional[str] = None,
    ) -> list[dict]:
        """Aggregate recent trace ids from chat tool-call rows."""
        if not self._tool_calls_has_trace_id:
            return []
        with self._get_read_connection() as conn:
            conn.row_factory = sqlite3.Row
            clauses = ["trace_id IS NOT NULL", "trace_id != ''"]
            params: list[Any] = []
            if session_id:
                clauses.append("session_id = ?")
                params.append(session_id)
            if tool_name:
                clauses.append("tool_name = ?")
                params.append(tool_name)
            where = f"WHERE {' AND '.join(clauses)}"
            params.append(max(1, int(limit)))
            rows = conn.execute(
                f"""
                SELECT trace_id, COUNT(*) AS tool_call_count, MAX(created_at) AS last_ts
                FROM tool_calls
                {where}
                GROUP BY trace_id
                ORDER BY last_ts DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
            return [dict(row) for row in rows]

    def trace_coverage(self, *, limit_event_types: int = 25) -> dict[str, Any]:
        """Return trace-id coverage summary for events and tool calls."""
        with self._get_read_connection() as conn:
            conn.row_factory = sqlite3.Row

            if self._events_has_trace_id:
                event_total = int(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] or 0)
                event_with_trace = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM events WHERE trace_id IS NOT NULL AND trace_id != ''"
                    ).fetchone()[0]
                    or 0
                )
                event_by_type_rows = conn.execute(
                    """
                    SELECT
                        event_type,
                        COUNT(*) AS total_count,
                        SUM(CASE WHEN trace_id IS NOT NULL AND trace_id != '' THEN 1 ELSE 0 END) AS with_trace_count,
                        SUM(CASE WHEN trace_id IS NULL OR trace_id = '' THEN 1 ELSE 0 END) AS without_trace_count
                    FROM events
                    GROUP BY event_type
                    ORDER BY total_count DESC, event_type ASC
                    LIMIT ?
                    """,
                    (max(1, int(limit_event_types)),),
                ).fetchall()
                event_by_type = [dict(row) for row in event_by_type_rows]
            else:
                event_total = int(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] or 0)
                event_with_trace = 0
                event_by_type_rows = conn.execute(
                    """
                    SELECT event_type, COUNT(*) AS total_count
                    FROM events
                    GROUP BY event_type
                    ORDER BY total_count DESC, event_type ASC
                    LIMIT ?
                    """,
                    (max(1, int(limit_event_types)),),
                ).fetchall()
                event_by_type = []
                for row in event_by_type_rows:
                    event_by_type.append(
                        {
                            "event_type": str(row["event_type"]),
                            "total_count": int(row["total_count"]),
                            "with_trace_count": 0,
                            "without_trace_count": int(row["total_count"]),
                        }
                    )

            if self._tool_calls_has_trace_id:
                tool_total = int(conn.execute("SELECT COUNT(*) FROM tool_calls").fetchone()[0] or 0)
                tool_with_trace = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM tool_calls WHERE trace_id IS NOT NULL AND trace_id != ''"
                    ).fetchone()[0]
                    or 0
                )
            else:
                tool_total = int(conn.execute("SELECT COUNT(*) FROM tool_calls").fetchone()[0] or 0)
                tool_with_trace = 0

        event_without_trace = max(0, event_total - event_with_trace)
        tool_without_trace = max(0, tool_total - tool_with_trace)
        return {
            "events": {
                "total": event_total,
                "with_trace_id": event_with_trace,
                "without_trace_id": event_without_trace,
                "coverage_pct": round((event_with_trace / event_total) * 100, 2)
                if event_total
                else 100.0,
                "by_event_type": event_by_type,
            },
            "tool_calls": {
                "total": tool_total,
                "with_trace_id": tool_with_trace,
                "without_trace_id": tool_without_trace,
                "coverage_pct": round((tool_with_trace / tool_total) * 100, 2)
                if tool_total
                else 100.0,
            },
        }
