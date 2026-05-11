"""Optional local SQLite/FTS cache for Apple mail metadata and body text."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.apple.models import LocalMailMessage, LocalPerson
from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.db import get_connection


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


class AppleMailIndexStore:
    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
        run_migrations(self.db_path)

    def upsert_messages(self, messages: list[LocalMailMessage]) -> int:
        if not messages:
            return 0
        rows = 0
        now = _utc_now()
        with get_connection(self.db_path) as conn:
            for message in messages:
                conn.execute(
                    """
                    INSERT INTO apple_mail_cache (
                        message_id, stable_ref, account_name, mailbox, subject, sender_name,
                        sender_email, received_at, sent_at, unread, flagged, body_preview,
                        body_text, source_mode, metadata_json, indexed_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(message_id) DO UPDATE SET
                        stable_ref = excluded.stable_ref,
                        account_name = excluded.account_name,
                        mailbox = excluded.mailbox,
                        subject = excluded.subject,
                        sender_name = excluded.sender_name,
                        sender_email = excluded.sender_email,
                        received_at = excluded.received_at,
                        sent_at = excluded.sent_at,
                        unread = excluded.unread,
                        flagged = excluded.flagged,
                        body_preview = excluded.body_preview,
                        body_text = excluded.body_text,
                        source_mode = excluded.source_mode,
                        metadata_json = excluded.metadata_json,
                        indexed_at = excluded.indexed_at,
                        updated_at = excluded.updated_at
                    """,
                    (
                        message.message_id,
                        message.stable_ref,
                        message.account_name,
                        message.mailbox,
                        message.subject,
                        message.sender.display_name,
                        message.sender.email,
                        message.received_at.isoformat() if message.received_at else None,
                        message.sent_at.isoformat() if message.sent_at else None,
                        1 if message.unread else 0,
                        1 if message.flagged else 0,
                        message.body_preview,
                        message.body_text,
                        message.source_mode,
                        json.dumps({}, ensure_ascii=True),
                        now,
                        now,
                    ),
                )
                rows += 1
            conn.commit()
        return rows

    def get(self, identifier: str) -> LocalMailMessage | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT *
                FROM apple_mail_cache
                WHERE message_id = ? OR stable_ref = ?
                LIMIT 1
                """,
                (identifier, identifier),
            ).fetchone()
        if row is None:
            return None
        return _row_to_message(row)

    def search(
        self,
        query: str,
        *,
        account: str | None = None,
        mailbox: str | None = None,
        unread_only: bool | None = None,
        flagged_only: bool | None = None,
        sender: str | None = None,
        subject: str | None = None,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        limit: int = 20,
    ) -> list[LocalMailMessage]:
        clauses: list[str] = []
        params: list[Any] = []
        if query.strip():
            clauses.append("apple_mail_fts MATCH ?")
            params.append(query.strip())
        if account:
            clauses.append("c.account_name = ?")
            params.append(account)
        if mailbox:
            clauses.append("c.mailbox = ?")
            params.append(mailbox)
        if unread_only is True:
            clauses.append("c.unread = 1")
        if unread_only is False:
            clauses.append("c.unread = 0")
        if flagged_only is True:
            clauses.append("c.flagged = 1")
        if flagged_only is False:
            clauses.append("c.flagged = 0")
        if sender:
            clauses.append("LOWER(c.sender_email) = LOWER(?)")
            params.append(sender)
        if subject:
            clauses.append("LOWER(c.subject) LIKE ?")
            params.append(f"%{subject.lower()}%")
        if date_from:
            clauses.append("c.received_at >= ?")
            params.append(date_from.isoformat())
        if date_to:
            clauses.append("c.received_at <= ?")
            params.append(date_to.isoformat())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT c.*
            FROM apple_mail_cache AS c
            {"JOIN apple_mail_fts AS f ON f.message_id = c.message_id" if query.strip() else ""}
            {where}
            ORDER BY c.received_at DESC
            LIMIT ?
            """
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(sql, (*params, max(1, int(limit)))).fetchall()
            except sqlite3.OperationalError:
                if not query.strip():
                    raise
                fallback_clauses = [
                    clause for clause in clauses if clause != "apple_mail_fts MATCH ?"
                ]
                fallback_params = [param for idx, param in enumerate(params) if idx != 0]
                fallback_clauses.insert(
                    0,
                    "(LOWER(c.subject) LIKE ? OR LOWER(c.sender_email) LIKE ? OR LOWER(COALESCE(c.body_preview, '')) LIKE ? OR LOWER(COALESCE(c.body_text, '')) LIKE ?)",  # noqa: E501
                )
                needle = f"%{query.strip().lower()}%"
                fallback_where = f"WHERE {' AND '.join(fallback_clauses)}"
                rows = conn.execute(
                    f"""
                    SELECT c.*
                    FROM apple_mail_cache AS c
                    {fallback_where}
                    ORDER BY c.received_at DESC
                    LIMIT ?
                    """,
                    (needle, needle, needle, needle, *fallback_params, max(1, int(limit))),
                ).fetchall()
        return [_row_to_message(row) for row in rows]

    def status(self) -> dict[str, Any]:
        with get_connection(self.db_path) as conn:
            total = int(conn.execute("SELECT COUNT(*) FROM apple_mail_cache").fetchone()[0])
            newest = conn.execute("SELECT MAX(indexed_at) FROM apple_mail_cache").fetchone()[0]
        return {"total_messages": total, "last_indexed_at": newest}


def _row_to_message(row: sqlite3.Row) -> LocalMailMessage:
    return LocalMailMessage(
        message_id=str(row["message_id"]),
        stable_ref=str(row["stable_ref"]),
        account_name=str(row["account_name"] or "") or None,
        mailbox=str(row["mailbox"] or "") or None,
        subject=str(row["subject"] or ""),
        sender=LocalPerson(
            display_name=str(row["sender_name"] or "") or None,
            email=str(row["sender_email"] or "") or None,
        ),
        received_at=_parse_dt(row["received_at"]),
        sent_at=_parse_dt(row["sent_at"]),
        unread=bool(row["unread"]),
        flagged=bool(row["flagged"]),
        body_preview=str(row["body_preview"] or ""),
        body_text=str(row["body_text"] or "") or None,
        source_mode=str(row["source_mode"] or "native"),  # type: ignore[arg-type]
    )
