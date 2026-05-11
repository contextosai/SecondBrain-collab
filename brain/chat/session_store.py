"""Session import/export helpers backed by SQLite chat tables."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.errors import SessionError
from brain.state import EventLog
from brain.state.db import get_connection, get_write_queue


@dataclass
class SessionMessage:
    """A single chat message."""

    role: str
    content: str
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    metadata: dict[str, Any] = field(default_factory=dict)
    tokens_estimate: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SessionMessage":
        return cls(
            role=str(data.get("role", "unknown")),
            content=str(data.get("content", "")),
            timestamp=str(data.get("timestamp") or datetime.now(timezone.utc).isoformat()),
            metadata=dict(data.get("metadata") or {}),
            tokens_estimate=data.get("tokens_estimate"),
        )


@dataclass
class SessionMetadata:
    """Metadata for a persisted session."""

    session_id: str
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    provider: str = ""
    model: str = ""
    web_mode: str = "auto"
    title: str = ""
    message_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SessionMetadata":
        return cls(
            session_id=str(data["session_id"]),
            created_at=str(data.get("created_at") or datetime.now(timezone.utc).isoformat()),
            updated_at=str(data.get("updated_at") or datetime.now(timezone.utc).isoformat()),
            provider=str(data.get("provider", "")),
            model=str(data.get("model", "")),
            web_mode=str(data.get("web_mode", "auto")),
            title=str(data.get("title", "")),
            message_count=int(data.get("message_count") or 0),
        )


@dataclass
class Session:
    """Full session payload used for import/export."""

    metadata: SessionMetadata
    messages: list[SessionMessage] = field(default_factory=list)

    def to_history(self) -> list[dict[str, str]]:
        return [{"role": m.role, "content": m.content} for m in self.messages]


@dataclass
class SessionEvent:
    """A single structured event from session_events."""

    event_id: int
    session_id: str
    ts: str
    type: str
    payload: dict[str, Any]


@dataclass
class SessionOverview:
    """Session metadata plus a compact latest-message preview."""

    metadata: SessionMetadata
    last_role: str = ""
    last_message_preview: str = ""

    def to_dict(self) -> dict[str, Any]:
        payload = self.metadata.to_dict()
        payload["last_role"] = self.last_role
        payload["last_message_preview"] = self.last_message_preview
        return payload


def _safe_json_loads(payload: str | None, default: Any) -> Any:
    if not payload:
        return default
    try:
        return json.loads(payload)
    except json.JSONDecodeError:
        return default


class SessionStore:
    """SQLite session import/export and load helpers."""

    def __init__(self, event_log: EventLog):
        self.event_log = event_log
        self.db_path = Path(event_log.db_path)

    def exists(self, session_id: str) -> bool:
        return self.event_log.get_chat_session(session_id) is not None

    def create(
        self,
        session_id: str,
        provider: str = "",
        model: str = "",
        web_mode: str = "auto",
        title: str = "",
    ) -> Session:
        if self.exists(session_id):
            raise SessionError(f"Session already exists: {session_id}", session_id=session_id)
        self.event_log.log_chat_session(
            session_id=session_id,
            provider=provider,
            model=model,
            web_mode=web_mode,
            title=title,
        )
        return self.load(session_id)

    def load(self, session_id: str) -> Session:
        session_row = self.event_log.get_chat_session(session_id)
        if session_row is None:
            raise SessionError(f"Session not found: {session_id}", session_id=session_id)

        metadata = SessionMetadata.from_dict(session_row)
        message_rows = self.event_log.get_chat_messages(session_id)
        messages: list[SessionMessage] = []
        for row in message_rows:
            messages.append(
                SessionMessage(
                    role=row["role"],
                    content=row["content"],
                    timestamp=row.get("created_at") or datetime.now(timezone.utc).isoformat(),
                    metadata=_safe_json_loads(row.get("metadata"), {}),
                    tokens_estimate=row.get("tokens_estimate"),
                )
            )
        return Session(metadata=metadata, messages=messages)

    def list_sessions(self, limit: int = 100) -> list[SessionMetadata]:
        rows = self.event_log.list_chat_sessions(limit=limit)
        return [SessionMetadata.from_dict(row) for row in rows]

    def get_last_message_preview(
        self, session_id: str, max_chars: int = 100
    ) -> tuple[str, str] | None:
        """Return ``(role, preview)`` for the latest chat message in a session."""
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT role, content
                FROM chat_messages
                WHERE session_id = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (session_id,),
            ).fetchone()
        if row is None:
            return None
        role = str(row[0] or "")
        content = str(row[1] or "").strip().replace("\n", " ")
        if len(content) > max_chars:
            content = content[: max(1, max_chars - 3)] + "..."
        return role, content

    def list_session_overviews(
        self, limit: int = 100, max_chars: int = 100
    ) -> list[SessionOverview]:
        """List sessions with latest-message previews for resume UX."""
        metadata_rows = self.list_sessions(limit=limit)
        if not metadata_rows:
            return []

        # Fetch all previews in a single connection to avoid N+1 connection leaks
        session_ids = [m.session_id for m in metadata_rows]
        placeholders = ",".join("?" for _ in session_ids)
        with get_connection(self.db_path) as conn:
            rows = conn.execute(
                f"""
                SELECT session_id, role, content
                FROM chat_messages
                WHERE id IN (
                    SELECT MAX(id) FROM chat_messages
                    WHERE session_id IN ({placeholders})
                    GROUP BY session_id
                )
                """,
                session_ids,
            ).fetchall()

        previews: dict[str, tuple[str, str]] = {}
        for row in rows:
            sid = str(row[0] or "")
            role = str(row[1] or "")
            content = str(row[2] or "").strip().replace("\n", " ")
            if len(content) > max_chars:
                content = content[: max(1, max_chars - 3)] + "..."
            previews[sid] = (role, content)

        overviews: list[SessionOverview] = []
        for metadata in metadata_rows:
            preview = previews.get(metadata.session_id)
            if preview is None:
                overviews.append(SessionOverview(metadata=metadata))
            else:
                overviews.append(
                    SessionOverview(
                        metadata=metadata,
                        last_role=preview[0],
                        last_message_preview=preview[1],
                    )
                )
        return overviews

    def delete(self, session_id: str) -> bool:
        """Delete a session and all its messages, events, and tool calls. Returns True if found."""
        if not self.exists(session_id):
            return False
        with get_connection(self.db_path) as conn:
            conn.execute("DELETE FROM session_events WHERE session_id = ?", (session_id,))
            conn.execute("DELETE FROM tool_calls WHERE session_id = ?", (session_id,))
            conn.execute("DELETE FROM chat_messages WHERE session_id = ?", (session_id,))
            conn.execute("DELETE FROM chat_sessions WHERE session_id = ?", (session_id,))
            conn.commit()
        return True

    def upsert_metadata(
        self,
        session_id: str,
        provider: str,
        model: str,
        web_mode: str,
        title: str | None = None,
    ) -> None:
        existing_title = title
        if existing_title is None:
            existing = self.event_log.get_chat_session(session_id)
            existing_title = str(existing.get("title", "")) if existing else ""
        self.event_log.log_chat_session(
            session_id=session_id,
            provider=provider,
            model=model,
            web_mode=web_mode,
            title=existing_title,
        )

    def append_event(
        self,
        session_id: str,
        event_type: str,
        payload: dict[str, Any],
        *,
        ts: str | None = None,
    ) -> int:
        """Append one row to session_events."""
        when = ts or datetime.now(timezone.utc).isoformat()
        row_id = get_write_queue(self.db_path).execute_sync(
            """
            INSERT INTO session_events (session_id, ts, type, payload_json)
            VALUES (?, ?, ?, ?)
            """,
            (session_id, when, event_type, json.dumps(payload, ensure_ascii=True)),
        )
        return int(row_id or 0)

    def list_events(
        self,
        session_id: str,
        *,
        after_event_id: int = 0,
        before_event_id: int | None = None,
        event_types: list[str] | None = None,
        limit: int = 1000,
    ) -> list[SessionEvent]:
        """Fetch ordered structured events for one session."""
        clauses = ["session_id = ?", "event_id > ?"]
        params: list[Any] = [session_id, max(0, int(after_event_id))]
        if before_event_id is not None:
            clauses.append("event_id <= ?")
            params.append(max(0, int(before_event_id)))
        if event_types:
            placeholders = ",".join("?" for _ in event_types)
            clauses.append(f"type IN ({placeholders})")
            params.extend(str(item) for item in event_types)
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            rows = conn.execute(
                f"""
                SELECT event_id, session_id, ts, type, payload_json
                FROM session_events
                WHERE {" AND ".join(clauses)}
                ORDER BY event_id ASC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()

        events: list[SessionEvent] = []
        for row in rows:
            payload = _safe_json_loads(row[4], {})
            if not isinstance(payload, dict):
                payload = {"value": payload}
            events.append(
                SessionEvent(
                    event_id=int(row[0]),
                    session_id=str(row[1]),
                    ts=str(row[2]),
                    type=str(row[3]),
                    payload=payload,
                )
            )
        return events

    def find_event(self, session_id: str, event_id: int) -> SessionEvent | None:
        rows = self.list_events(
            session_id,
            after_event_id=max(0, int(event_id) - 1),
            before_event_id=int(event_id),
            limit=1,
        )
        return rows[0] if rows else None

    def list_resume_points(self, session_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        events = self.list_events(session_id, limit=max(50, limit * 5))
        points: list[dict[str, Any]] = []
        for event in reversed(events):
            payload = event.payload if isinstance(event.payload, dict) else {}
            if event.type == "session_checkpoint":
                points.append(
                    {
                        "event_id": event.event_id,
                        "ts": event.ts,
                        "type": event.type,
                        "checkpoint_type": str(payload.get("checkpoint_type") or "checkpoint"),
                        "status": str(payload.get("status") or ""),
                        "summary_text": str(payload.get("summary_text") or ""),
                        "resume_cursor": payload.get("resume_cursor"),
                    }
                )
            elif event.type == "approval_required":
                points.append(
                    {
                        "event_id": event.event_id,
                        "ts": event.ts,
                        "type": event.type,
                        "checkpoint_type": "approval",
                        "status": "awaiting_approval",
                        "summary_text": str(
                            payload.get("reason") or "Approval required to continue this turn."
                        ),
                        "resume_cursor": payload.get("request_id"),
                    }
                )
            elif event.type == "completed":
                points.append(
                    {
                        "event_id": event.event_id,
                        "ts": event.ts,
                        "type": event.type,
                        "checkpoint_type": "completed",
                        "status": "completed",
                        "summary_text": str(payload.get("text") or "Completed turn"),
                        "resume_cursor": payload.get("approval_request_id"),
                    }
                )
            if len(points) >= limit:
                break
        return points

    def resolve_resume_point(
        self,
        session_id: str,
        *,
        event_id: int | None = None,
        resume_cursor: str | None = None,
    ) -> tuple[SessionEvent, dict[str, Any]]:
        events = self.list_events(session_id, limit=1000)
        selected: SessionEvent | None = None
        normalized_cursor = str(resume_cursor or "").strip()
        if event_id is not None:
            selected = next((event for event in events if event.event_id == int(event_id)), None)
        elif normalized_cursor:
            selected = next(
                (
                    event
                    for event in reversed(events)
                    if isinstance(event.payload, dict)
                    and str(
                        event.payload.get("resume_cursor") or event.payload.get("request_id") or ""
                    )
                    == normalized_cursor
                ),
                None,
            )
        if selected is None:
            selected = next(
                (event for event in reversed(events) if event.type == "session_checkpoint"), None
            )
        if selected is None and events:
            selected = events[-1]
        if selected is None:
            raise SessionError("Session has no resume points", session_id=session_id)
        payload = selected.payload if isinstance(selected.payload, dict) else {}
        summary = str(
            payload.get("summary_text")
            or payload.get("message")
            or payload.get("reason")
            or payload.get("text")
            or f"{selected.type} at event {selected.event_id}"
        ).strip()
        preserved_state = (
            dict(payload.get("continuity") or {})
            if isinstance(payload.get("continuity"), dict)
            else {}
        )
        context = {
            "source_session_id": session_id,
            "source_event_id": selected.event_id,
            "source_event_type": selected.type,
            "source_ts": selected.ts,
            "resume_cursor": payload.get("resume_cursor") or payload.get("request_id"),
            "summary_text": summary,
            "preserved_state": preserved_state,
        }
        return selected, context

    def branch_from_resume_point(
        self,
        source_session_id: str,
        *,
        event_id: int | None = None,
        resume_cursor: str | None = None,
        target_session_id: str | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        source = self.load(source_session_id)
        selected, context = self.resolve_resume_point(
            source_session_id,
            event_id=event_id,
            resume_cursor=resume_cursor,
        )
        branch_session_id = target_session_id or f"{source_session_id}_branch_{uuid4().hex[:8]}"
        branch_title = title or (source.metadata.title or source_session_id)
        branch_title = f"{branch_title} (branch)"
        self.create(
            branch_session_id,
            provider=source.metadata.provider,
            model=source.metadata.model,
            web_mode=source.metadata.web_mode,
            title=branch_title,
        )
        continuity_lines = [
            f"[Resume branch from {source_session_id}]",
            f"Source event: #{selected.event_id} ({selected.type})",
            f"Summary: {context['summary_text']}",
        ]
        preserved_state = context.get("preserved_state") or {}
        if isinstance(preserved_state, dict):
            continuity_lines.extend(
                f"- {key}: {value}"
                for key, value in preserved_state.items()
                if value not in (None, "", [], {})
            )
        self.event_log.log_chat_message(
            branch_session_id,
            "system",
            "\n".join(continuity_lines),
            metadata={"resume_context": context},
        )
        checkpoint_payload = {
            "session_id": branch_session_id,
            "checkpoint_type": "resume_seed",
            "status": "ready",
            "summary_text": str(context["summary_text"]),
            "resume_cursor": context.get("resume_cursor"),
            "continuity": context,
        }
        self.append_event(branch_session_id, "session_checkpoint", checkpoint_payload)
        return {
            "session_id": branch_session_id,
            "source_session_id": source_session_id,
            "source_event_id": selected.event_id,
            "resume_cursor": context.get("resume_cursor"),
            "summary_text": context["summary_text"],
            "continuity": context,
        }

    def export_jsonl(self, session_id: str, path: Path) -> Path:
        session = self.load(session_id)
        save_to_jsonl(
            messages=[m.to_dict() for m in session.messages],
            path=path,
            metadata=session.metadata.to_dict(),
        )
        return path

    def import_jsonl(
        self,
        path: Path,
        session_id_override: str | None = None,
        replace: bool = False,
    ) -> str:
        metadata, messages = load_from_jsonl(path)
        source_session_id = str(metadata.get("session_id") or "")
        if not source_session_id and not session_id_override:
            raise SessionError("JSONL metadata missing session_id")
        session_id = session_id_override or source_session_id

        existing = self.exists(session_id)
        if existing and not replace:
            raise SessionError(
                f"Session already exists: {session_id}. Use --session to import into a new id.",
                session_id=session_id,
            )

        created_at = str(metadata.get("created_at") or datetime.now(timezone.utc).isoformat())
        updated_at = str(metadata.get("updated_at") or created_at)
        provider = str(metadata.get("provider", ""))
        model = str(metadata.get("model", ""))
        web_mode = str(metadata.get("web_mode", "auto"))
        title = str(metadata.get("title", ""))

        with get_connection(self.db_path) as conn:
            if existing and replace:
                conn.execute("DELETE FROM session_events WHERE session_id = ?", (session_id,))
                conn.execute("DELETE FROM tool_calls WHERE session_id = ?", (session_id,))
                conn.execute("DELETE FROM chat_messages WHERE session_id = ?", (session_id,))
                conn.execute("DELETE FROM chat_sessions WHERE session_id = ?", (session_id,))

            conn.execute(
                """
                INSERT INTO chat_sessions (
                    session_id, created_at, provider, model, web_mode, title, updated_at, message_count
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 0)
                ON CONFLICT(session_id) DO UPDATE SET
                    provider=excluded.provider,
                    model=excluded.model,
                    web_mode=excluded.web_mode,
                    title=excluded.title,
                    updated_at=excluded.updated_at
                """,  # noqa: E501
                (session_id, created_at, provider, model, web_mode, title, updated_at),
            )

            for message in messages:
                conn.execute(
                    """
                    INSERT INTO chat_messages (
                        session_id, role, content, created_at, tokens_estimate, metadata
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        session_id,
                        str(message.get("role", "unknown")),
                        str(message.get("content", "")),
                        str(message.get("timestamp") or datetime.now(timezone.utc).isoformat()),
                        message.get("tokens_estimate"),
                        json.dumps(message.get("metadata", {}), ensure_ascii=True),
                    ),
                )

            conn.execute(
                """
                UPDATE chat_sessions
                SET message_count = (SELECT COUNT(*) FROM chat_messages WHERE session_id = ?),
                    updated_at = ?
                WHERE session_id = ?
                """,
                (session_id, updated_at, session_id),
            )
            conn.commit()

        return session_id


def save_to_jsonl(
    messages: list[dict[str, Any]],
    path: Path,
    metadata: dict[str, Any],
) -> None:
    """Save a chat session payload to JSONL."""
    path.parent.mkdir(parents=True, exist_ok=True)

    with open(path, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(metadata, ensure_ascii=False) + "\n")
        for message in messages:
            entry = {
                "role": message.get("role", "unknown"),
                "content": message.get("content", ""),
                "timestamp": message.get("timestamp") or datetime.now(timezone.utc).isoformat(),
                "metadata": message.get("metadata") or {},
                "tokens_estimate": message.get("tokens_estimate"),
            }
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def load_from_jsonl(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Load session metadata and messages from JSONL."""
    with open(path, encoding="utf-8") as handle:
        lines = [line.strip() for line in handle if line.strip()]

    if not lines:
        return {}, []

    metadata = json.loads(lines[0])
    messages: list[dict[str, Any]] = []
    for line in lines[1:]:
        data = json.loads(line)
        messages.append(
            {
                "role": str(data.get("role", "unknown")),
                "content": str(data.get("content", "")),
                "timestamp": data.get("timestamp") or datetime.now(timezone.utc).isoformat(),
                "metadata": dict(data.get("metadata") or {}),
                "tokens_estimate": data.get("tokens_estimate"),
            }
        )
    return metadata, messages
