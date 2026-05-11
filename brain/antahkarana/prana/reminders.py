"""Prana — reminder queue for deferred impulses with retry scheduling."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from brain.antahkarana.db import ensure_schema, get_connection


@dataclass
class Reminder:
    """A deferred impulse with a retry schedule."""

    id: str
    impulse_data: dict[str, Any]
    reason: str
    retry_at: datetime
    attempts: int = 0
    completed: bool = False


class ReminderQueue:
    """Persist deferred impulses with retry_at scheduling."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        ensure_schema(self._db_path)

    def push(
        self,
        impulse_data: dict[str, Any],
        reason: str,
        retry_at: datetime,
    ) -> str:
        """Add a reminder and return its id."""
        reminder_id = uuid.uuid4().hex[:16]
        with get_connection(self._db_path) as conn:
            conn.execute(
                """INSERT INTO prana_reminders
                   (id, impulse_json, reason, retry_at, attempts, completed)
                   VALUES (?, ?, ?, ?, 0, 0)""",
                (
                    reminder_id,
                    json.dumps(impulse_data, default=str),
                    reason,
                    retry_at.isoformat(),
                ),
            )
            conn.commit()
        return reminder_id

    def pop_due(self, now: datetime | None = None) -> list[Reminder]:
        """Return all reminders due for processing and increment their attempt count."""
        now = now or datetime.now(timezone.utc)
        with get_connection(self._db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM prana_reminders WHERE completed = 0 AND retry_at <= ? ORDER BY retry_at",  # noqa: E501
                (now.isoformat(),),
            ).fetchall()
            reminders = []
            for r in rows:
                conn.execute(
                    "UPDATE prana_reminders SET attempts = attempts + 1 WHERE id = ?",
                    (r["id"],),
                )
                reminders.append(
                    Reminder(
                        id=r["id"],
                        impulse_data=json.loads(r["impulse_json"]),
                        reason=r["reason"] or "",
                        retry_at=datetime.fromisoformat(r["retry_at"]).replace(tzinfo=timezone.utc),
                        attempts=r["attempts"] + 1,
                        completed=False,
                    )
                )
            conn.commit()
        return reminders

    def complete(self, reminder_id: str) -> None:
        """Mark a reminder as completed."""
        with get_connection(self._db_path) as conn:
            conn.execute(
                "UPDATE prana_reminders SET completed = 1 WHERE id = ?",
                (reminder_id,),
            )
            conn.commit()

    def pending_count(self) -> int:
        """Return count of uncompleted reminders."""
        with get_connection(self._db_path) as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM prana_reminders WHERE completed = 0"
            ).fetchone()[0]
