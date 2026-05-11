"""SQLite-backed store for user feedback and strategy corrections."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.db.topology import StateDatabase, resolve_db_path
from brain.intelligence.models import FeedbackRecord
from brain.state.db import get_connection
from brain.state.event_log import EventLog


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=True)


def _json_loads_dict(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, str) or not payload:
        return {}
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        return {}
    if isinstance(data, dict):
        return data
    return {}


def _feedback_from_row(row: sqlite3.Row) -> FeedbackRecord:
    return FeedbackRecord(
        feedback_id=str(row["feedback_id"]),
        feedback_type=str(row["feedback_type"]),
        context_summary=str(row["context_summary"]),
        correction=str(row["correction"]),
        session_id=row["session_id"],
        turn_id=row["turn_id"],
        original_response=str(row["original_response"]),
        applied=bool(int(row["applied"])),
        strategy_adjustment=str(row["strategy_adjustment"]),
        metadata=_json_loads_dict(row["metadata_json"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


_SELECT_COLS = """
    feedback_id, session_id, turn_id, feedback_type, context_summary,
    correction, original_response, applied, strategy_adjustment,
    metadata_json, created_at, updated_at
"""


_VALID_FEEDBACK_TYPES = {"correction", "rating", "tip"}


class FeedbackStore:
    """CRUD operations for the feedback table."""

    def __init__(
        self,
        db_path: Path,
        *,
        event_log: EventLog | None = None,
    ):
        self.db_path = resolve_db_path(db_path, StateDatabase.MEMORY)
        self.event_log = event_log

    def add(self, record: FeedbackRecord) -> FeedbackRecord:
        if record.feedback_type not in _VALID_FEEDBACK_TYPES:
            raise ValueError(
                f"Invalid feedback_type '{record.feedback_type}'. "
                f"Must be one of: {', '.join(sorted(_VALID_FEEDBACK_TYPES))}"
            )
        now = _utc_now()
        feedback_id = record.feedback_id or f"fb_{uuid4().hex}"

        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO feedback (
                    feedback_id, session_id, turn_id, feedback_type,
                    context_summary, correction, original_response,
                    applied, strategy_adjustment, metadata_json,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    feedback_id,
                    record.session_id,
                    record.turn_id,
                    record.feedback_type,
                    record.context_summary,
                    record.correction,
                    record.original_response,
                    1 if record.applied else 0,
                    record.strategy_adjustment,
                    _json_dumps(record.metadata),
                    record.created_at or now,
                    now,
                ),
            )

        stored = self.get(feedback_id)
        if stored is None:
            raise RuntimeError("Failed to add feedback record")
        self._audit("add", feedback_id=stored.feedback_id, before=None, after=stored.to_dict())
        return stored

    def get(self, feedback_id: str) -> FeedbackRecord | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                f"SELECT {_SELECT_COLS} FROM feedback WHERE feedback_id = ? LIMIT 1",
                (feedback_id,),
            ).fetchone()
        if row is None:
            return None
        return _feedback_from_row(row)

    def list_recent(
        self,
        *,
        feedback_type: str | None = None,
        limit: int = 50,
    ) -> list[FeedbackRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if feedback_type:
            clauses.append("feedback_type = ?")
            params.append(feedback_type)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))

        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT {_SELECT_COLS}
                FROM feedback
                {where}
                ORDER BY created_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [_feedback_from_row(row) for row in rows]

    def list_unapplied(self, *, limit: int = 100) -> list[FeedbackRecord]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT {_SELECT_COLS}
                FROM feedback
                WHERE applied = 0
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
        return [_feedback_from_row(row) for row in rows]

    def mark_applied(self, feedback_id: str, strategy_adjustment: str = "") -> FeedbackRecord:
        current = self.get(feedback_id)
        if current is None:
            raise ValueError(f"Feedback not found: {feedback_id}")

        now = _utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE feedback
                SET applied = 1, strategy_adjustment = ?, updated_at = ?
                WHERE feedback_id = ?
                """,
                (strategy_adjustment or current.strategy_adjustment, now, feedback_id),
            )

        updated = self.get(feedback_id)
        if updated is None:
            raise RuntimeError("Failed to update feedback record")
        self._audit(
            "mark_applied",
            feedback_id=feedback_id,
            before=current.to_dict(),
            after=updated.to_dict(),
        )
        return updated

    def _audit(
        self,
        action: str,
        *,
        feedback_id: str,
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
    ) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type="feedback_mutation",
            actor="system",
            inputs={"action": action, "feedback_id": feedback_id},
            outputs={"before": before, "after": after},
            status="completed",
            trace_id=f"feedback:{action}:{feedback_id}",
            metadata={"source": "FeedbackStore"},
        )
