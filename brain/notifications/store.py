"""SQLite-backed :class:`NotificationStore`.

Standalone DB at ``<state_dir>/notifications.db``. Kept out of the main
runtime.db topology so the typed-notifications surface is decoupled from
the core migration stream — the feature ships without touching any other
schema files.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from brain.config import get_state_dir
from brain.notifications.models import (
    Notification,
    NotificationRecipientType,
    NotificationSeverity,
)

_DEFAULT_DB_FILENAME = "notifications.db"


def _default_db_path() -> Path:
    return get_state_dir() / _DEFAULT_DB_FILENAME


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row_to_notification(row: sqlite3.Row) -> Notification:
    try:
        meta = json.loads(row["metadata"] or "{}")
        if not isinstance(meta, dict):
            meta = {}
    except (json.JSONDecodeError, TypeError):
        meta = {}
    return Notification(
        notification_id=row["notification_id"],
        recipient_type=NotificationRecipientType(row["recipient_type"] or "user"),
        recipient_id=row["recipient_id"] or "",
        type=row["type"],
        severity=NotificationSeverity(row["severity"] or "info"),
        subject=row["subject"] or "",
        body=row["body"] or "",
        subject_type=row["subject_type"] or "",
        subject_id=row["subject_id"] or "",
        read=bool(row["read"]),
        archived=bool(row["archived"]),
        created_at=row["created_at"],
        read_at=row["read_at"],
        archived_at=row["archived_at"],
        metadata=meta,
    )


class NotificationStore:
    """SQLite persistence for :class:`Notification` records."""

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
                CREATE TABLE IF NOT EXISTS notifications (
                    notification_id TEXT PRIMARY KEY,
                    recipient_type  TEXT NOT NULL DEFAULT 'user',
                    recipient_id    TEXT NOT NULL DEFAULT '',
                    type            TEXT NOT NULL,
                    severity        TEXT NOT NULL DEFAULT 'info',
                    subject         TEXT NOT NULL DEFAULT '',
                    body            TEXT NOT NULL DEFAULT '',
                    subject_type    TEXT NOT NULL DEFAULT '',
                    subject_id      TEXT NOT NULL DEFAULT '',
                    read            INTEGER NOT NULL DEFAULT 0,
                    archived        INTEGER NOT NULL DEFAULT 0,
                    created_at      TEXT NOT NULL,
                    read_at         TEXT,
                    archived_at     TEXT,
                    metadata        TEXT NOT NULL DEFAULT '{}'
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_notifications_recipient "
                "ON notifications (recipient_type, recipient_id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_notifications_unread "
                "ON notifications (read, archived, created_at)"
            )
            conn.commit()

    # ------------------------------------------------------------------
    # writes
    # ------------------------------------------------------------------

    def emit(self, notification: Notification) -> Notification:
        """Persist a notification and return the stored record."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO notifications (
                    notification_id, recipient_type, recipient_id, type, severity,
                    subject, body, subject_type, subject_id, read, archived,
                    created_at, read_at, archived_at, metadata
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    notification.notification_id,
                    notification.recipient_type.value,
                    notification.recipient_id,
                    notification.type,
                    notification.severity.value,
                    notification.subject,
                    notification.body,
                    notification.subject_type,
                    notification.subject_id,
                    int(notification.read),
                    int(notification.archived),
                    notification.created_at,
                    notification.read_at,
                    notification.archived_at,
                    json.dumps(notification.metadata, ensure_ascii=False),
                ),
            )
            conn.commit()
        _emit_ws("notification.new", notification)
        return notification

    def mark_read(self, notification_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE notifications SET read=1, read_at=? WHERE notification_id=? AND read=0",
                (_now_iso(), notification_id),
            )
            conn.commit()
        if cur.rowcount > 0:
            _emit_ws_id("notification.read", notification_id)
        return cur.rowcount > 0

    def mark_unread(self, notification_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE notifications SET read=0, read_at=NULL WHERE notification_id=?",
                (notification_id,),
            )
            conn.commit()
        return cur.rowcount > 0

    def archive(self, notification_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE notifications SET archived=1, archived_at=? "
                "WHERE notification_id=? AND archived=0",
                (_now_iso(), notification_id),
            )
            conn.commit()
        if cur.rowcount > 0:
            _emit_ws_id("notification.archived", notification_id)
        return cur.rowcount > 0

    def mark_all_read(
        self,
        *,
        recipient_type: NotificationRecipientType | None = None,
        recipient_id: str | None = None,
    ) -> int:
        clauses = ["read = 0"]
        params: list = []
        if recipient_type is not None:
            clauses.append("recipient_type = ?")
            params.append(recipient_type.value)
        if recipient_id is not None:
            clauses.append("recipient_id = ?")
            params.append(recipient_id)
        sql = "UPDATE notifications SET read=1, read_at=? WHERE " + " AND ".join(clauses)
        with self._connect() as conn:
            cur = conn.execute(sql, [_now_iso(), *params])
            conn.commit()
        return cur.rowcount

    def clear(
        self,
        *,
        recipient_type: NotificationRecipientType | None = None,
        only_archived: bool = False,
    ) -> int:
        clauses: list[str] = []
        params: list = []
        if recipient_type is not None:
            clauses.append("recipient_type = ?")
            params.append(recipient_type.value)
        if only_archived:
            clauses.append("archived = 1")
        sql = "DELETE FROM notifications"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        with self._connect() as conn:
            cur = conn.execute(sql, params)
            conn.commit()
        return cur.rowcount

    # ------------------------------------------------------------------
    # reads
    # ------------------------------------------------------------------

    def get(self, notification_id: str) -> Notification | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM notifications WHERE notification_id = ?",
                (notification_id,),
            ).fetchone()
        return _row_to_notification(row) if row is not None else None

    def list(
        self,
        *,
        recipient_type: NotificationRecipientType | None = None,
        recipient_id: str | None = None,
        only_unread: bool = False,
        include_archived: bool = False,
        severity: NotificationSeverity | None = None,
        type: str | None = None,
        limit: int = 100,
    ) -> list[Notification]:
        clauses: list[str] = []
        params: list = []
        if recipient_type is not None:
            clauses.append("recipient_type = ?")
            params.append(recipient_type.value)
        if recipient_id is not None:
            clauses.append("recipient_id = ?")
            params.append(recipient_id)
        if only_unread:
            clauses.append("read = 0")
        if not include_archived:
            clauses.append("archived = 0")
        if severity is not None:
            clauses.append("severity = ?")
            params.append(severity.value)
        if type is not None:
            clauses.append("type = ?")
            params.append(type)

        sql = "SELECT * FROM notifications"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_row_to_notification(r) for r in rows]

    def counts(self) -> dict[str, int]:
        """Return quick aggregates: total / unread / action_required / archived."""
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0]
            unread = conn.execute(
                "SELECT COUNT(*) FROM notifications WHERE read=0 AND archived=0"
            ).fetchone()[0]
            action = conn.execute(
                "SELECT COUNT(*) FROM notifications "
                "WHERE severity='action_required' AND read=0 AND archived=0"
            ).fetchone()[0]
            archived = conn.execute(
                "SELECT COUNT(*) FROM notifications WHERE archived=1"
            ).fetchone()[0]
        return {
            "total": int(total),
            "unread": int(unread),
            "action_required": int(action),
            "archived": int(archived),
        }


# ---------------------------------------------------------------------------
# WS broadcast helpers — best-effort, never raise into callers
# ---------------------------------------------------------------------------


def _emit_ws(event_type: str, notification: Notification) -> None:
    try:
        from brain.serve.ws_hub import emit as hub_emit

        hub_emit(
            event_type,
            {
                "notification_id": notification.notification_id,
                "type": notification.type,
                "severity": notification.severity.value,
                "recipient_type": notification.recipient_type.value,
                "recipient_id": notification.recipient_id,
                "subject": notification.subject,
            },
        )
    except Exception:
        pass


def _emit_ws_id(event_type: str, notification_id: str) -> None:
    try:
        from brain.serve.ws_hub import emit as hub_emit

        hub_emit(event_type, {"notification_id": notification_id})
    except Exception:
        pass
