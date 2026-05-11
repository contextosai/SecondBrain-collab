"""Proactive chief-of-staff summaries for task and knowledge follow-up."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.db.topology import StateDatabase, resolve_db_path
from brain.intelligence.autonomous import ResearchQueueStore
from brain.open_loops import scan_open_loops
from brain.state.db import get_connection
from brain.state.event_log import EventLog
from brain.workflows.scheduler import Scheduler


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=True)


def _json_loads_dict(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, str) or not payload:
        return {}
    try:
        value = json.loads(payload)
    except json.JSONDecodeError:
        return {}
    if isinstance(value, dict):
        return value
    return {}


@dataclass(frozen=True)
class ChiefNote:
    note_id: str
    status: str
    title: str
    content: str
    priority: float
    source: dict[str, Any] = field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "note_id": self.note_id,
            "status": self.status,
            "title": self.title,
            "content": self.content,
            "priority": self.priority,
            "source": dict(self.source),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


def _row_to_note(row: Any) -> ChiefNote:
    return ChiefNote(
        note_id=str(row["note_id"]),
        status=str(row["status"]),
        title=str(row["title"]),
        content=str(row["content"]),
        priority=float(row["priority"]),
        source=_json_loads_dict(row["source_json"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class ChiefOfStaffStore:
    """CRUD for chief_of_staff_notes."""

    def __init__(self, db_path: Path, *, event_log: EventLog | None = None):
        self.db_path = resolve_db_path(db_path, StateDatabase.MEMORY)
        self.event_log = event_log

    def add(self, note: ChiefNote) -> ChiefNote:
        now = _utc_now()
        note_id = note.note_id or f"cos_{uuid4().hex}"
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO chief_of_staff_notes (
                    note_id, status, title, content, priority, source_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    note_id,
                    note.status or "active",
                    note.title,
                    note.content,
                    float(note.priority),
                    _json_dumps(note.source),
                    note.created_at or now,
                    now,
                ),
            )
            conn.commit()
        stored = self.get(note_id)
        if stored is None:
            raise RuntimeError("Failed to store chief-of-staff note")
        self._audit("add", note_id=note_id, after=stored.to_dict())
        return stored

    def get(self, note_id: str) -> ChiefNote | None:
        import sqlite3

        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT note_id, status, title, content, priority, source_json, created_at, updated_at
                FROM chief_of_staff_notes
                WHERE note_id = ?
                LIMIT 1
                """,  # noqa: E501
                (note_id,),
            ).fetchone()
        if row is None:
            return None
        return _row_to_note(row)

    def list(self, *, status: str | None = "active", limit: int = 20) -> list[ChiefNote]:
        import sqlite3

        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT note_id, status, title, content, priority, source_json, created_at, updated_at
                FROM chief_of_staff_notes
                {where}
                ORDER BY priority DESC, created_at DESC
                LIMIT ?
                """,  # noqa: E501
                tuple(params),
            ).fetchall()
        return [_row_to_note(row) for row in rows]

    def _audit(
        self,
        action: str,
        *,
        note_id: str,
        after: dict[str, Any] | None = None,
    ) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type="chief_note_mutation",
            actor="chief_of_staff",
            inputs={"action": action, "note_id": note_id},
            outputs={"after": after},
            status="completed",
            trace_id=f"chief_note:{action}:{note_id}",
            metadata={"source": "ChiefOfStaffStore"},
        )


class ChiefOfStaff:
    """Generate proactive operational notes from tasks, loops, and research backlog."""

    def __init__(
        self,
        *,
        db_path: Path,
        vault_path: Path,
        research_queue_store: ResearchQueueStore,
        event_log: EventLog,
    ):
        self.db_path = resolve_db_path(db_path, StateDatabase.MEMORY)
        self.vault_path = Path(vault_path)
        self.research_queue_store = research_queue_store
        self.event_log = event_log
        self.scheduler = Scheduler(self.db_path)
        self.store = ChiefOfStaffStore(self.db_path, event_log=event_log)

    def run(self, *, dry_run: bool = False, limit: int = 10) -> list[ChiefNote]:
        notes = self._generate_notes(limit=max(1, int(limit)))
        self.event_log.log_event(
            event_type="chief_of_staff_run",
            actor="chief_of_staff",
            inputs={"dry_run": dry_run, "limit": limit},
            outputs={"notes_generated": len(notes)},
            status="completed",
        )
        if dry_run:
            return notes
        stored: list[ChiefNote] = []
        for note in notes:
            stored.append(self.store.add(note))
        return stored

    def list_notes(self, *, status: str | None = "active", limit: int = 20) -> list[ChiefNote]:
        return self.store.list(status=status, limit=limit)

    def _generate_notes(self, *, limit: int) -> list[ChiefNote]:
        notes: list[ChiefNote] = []
        pending_research = self.research_queue_store.count(status="pending")
        due_tasks = self.scheduler.get_due_tasks()
        open_loops = scan_open_loops(self.vault_path, limit=200)

        if pending_research > 0:
            notes.append(
                self._note(
                    title="Clear autonomous research backlog",
                    content=(
                        f"{pending_research} pending research item(s) are waiting. "
                        "Run `sb brain research-queue run` to generate knowledge patches."
                    ),
                    priority=min(1.0, 0.5 + pending_research * 0.02),
                    source={"pending_research_items": pending_research},
                )
            )

        if due_tasks:
            preview = ", ".join(task["title"] for task in due_tasks[:3])
            notes.append(
                self._note(
                    title="Due scheduled tasks need attention",
                    content=(
                        f"{len(due_tasks)} scheduled task(s) are due. "
                        f"Top items: {preview if preview else 'n/a'}."
                    ),
                    priority=min(1.0, 0.45 + len(due_tasks) * 0.03),
                    source={"due_task_count": len(due_tasks)},
                )
            )

        if open_loops:
            preview = ", ".join(f"{item['kind']}:{item['text'][:28]}" for item in open_loops[:3])
            notes.append(
                self._note(
                    title="Open loops are accumulating in vault",
                    content=(
                        f"{len(open_loops)} open loop marker(s) found. "
                        f"Examples: {preview if preview else 'n/a'}."
                    ),
                    priority=min(1.0, 0.4 + len(open_loops) * 0.01),
                    source={"open_loop_count": len(open_loops)},
                )
            )

        if not notes:
            notes.append(
                self._note(
                    title="No urgent proactive actions",
                    content="No due scheduled tasks, open loops, or pending research backlog were found.",  # noqa: E501
                    priority=0.2,
                    source={"status": "clear"},
                )
            )

        notes.sort(key=lambda n: n.priority, reverse=True)
        return notes[:limit]

    @staticmethod
    def _note(*, title: str, content: str, priority: float, source: dict[str, Any]) -> ChiefNote:
        now = _utc_now()
        return ChiefNote(
            note_id=f"cos_{uuid4().hex}",
            status="active",
            title=title,
            content=content,
            priority=max(0.0, min(1.0, float(priority))),
            source=source,
            created_at=now,
            updated_at=now,
        )
