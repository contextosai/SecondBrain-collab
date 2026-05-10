"""Lightweight agent task CRUD store."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from brain.state.db import get_connection
from brain.db.topology import StateDatabase, resolve_db_path


TaskStatus = Literal["open", "in_progress", "blocked", "done", "cancelled"]
TaskPriority = Literal["low", "medium", "high", "critical"]

_ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "open": {"open", "in_progress", "blocked", "done", "cancelled"},
    "in_progress": {"in_progress", "blocked", "done", "cancelled"},
    "blocked": {"blocked", "open", "in_progress", "cancelled"},
    "done": {"done"},
    "cancelled": {"cancelled"},
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class AgentTask(BaseModel):
    """Minimal task model for agent-created follow-ups."""

    task_id: str = Field(default_factory=lambda: f"task_{uuid4().hex[:12]}")
    title: str = Field(min_length=1)
    description: str = ""
    status: TaskStatus = "open"
    priority: TaskPriority = "medium"
    labels: list[str] = Field(default_factory=list)
    due_at: str | None = None
    parent_id: str | None = None
    blockers: list[str] = Field(default_factory=list)
    source: str = "agent"
    owner: str = ""
    owner_person_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=_utc_now)
    updated_at: str = Field(default_factory=_utc_now)


class TaskUpdate(BaseModel):
    """Partial task update payload."""

    title: str | None = None
    description: str | None = None
    status: TaskStatus | None = None
    priority: TaskPriority | None = None
    labels: list[str] | None = None
    due_at: str | None = None
    parent_id: str | None = None
    blockers: list[str] | None = None
    source: str | None = None
    owner: str | None = None
    owner_person_id: str | None = None
    metadata: dict[str, Any] | None = None


class AgentTaskStore:
    """SQLite-backed CRUD store for lightweight agent tasks."""

    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.WORK)

    def create(self, task: AgentTask) -> AgentTask:
        now = _utc_now()
        stored = task.model_copy(update={"created_at": task.created_at or now, "updated_at": now})
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO agent_tasks (
                    task_id, title, description, status, priority, labels_json,
                    due_at, parent_id, blockers_json, source, owner, owner_person_id,
                    metadata_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    stored.task_id,
                    stored.title,
                    stored.description,
                    stored.status,
                    stored.priority,
                    json.dumps(stored.labels, ensure_ascii=True),
                    stored.due_at,
                    stored.parent_id,
                    json.dumps(stored.blockers, ensure_ascii=True),
                    stored.source,
                    stored.owner,
                    stored.owner_person_id,
                    json.dumps(stored.metadata, ensure_ascii=True, sort_keys=True),
                    stored.created_at,
                    stored.updated_at,
                ),
            )
        return stored

    def get(self, task_id: str) -> AgentTask | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM agent_tasks WHERE task_id = ? LIMIT 1",
                (task_id,),
            ).fetchone()
        if row is None:
            return None
        return self._row_to_task(row)

    def update(self, task_id: str, patch: TaskUpdate) -> AgentTask:
        current = self.get(task_id)
        if current is None:
            raise KeyError(f"Unknown task_id: {task_id}")
        nullable_fields = {"due_at", "parent_id", "owner_person_id"}
        data = {
            key: value
            for key, value in patch.model_dump(exclude_unset=True).items()
            if value is not None or key in nullable_fields
        }
        if "status" in data:
            next_status = str(data["status"])
            if next_status not in _ALLOWED_TRANSITIONS[current.status]:
                raise ValueError(
                    f"Invalid task status transition: {current.status} -> {next_status}"
                )

        merged = current.model_copy(
            update={
                **data,
                "updated_at": _utc_now(),
            }
        )
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE agent_tasks
                SET title = ?, description = ?, status = ?, priority = ?,
                    labels_json = ?, due_at = ?, parent_id = ?, blockers_json = ?,
                    source = ?, owner = ?, owner_person_id = ?, metadata_json = ?, updated_at = ?
                WHERE task_id = ?
                """,
                (
                    merged.title,
                    merged.description,
                    merged.status,
                    merged.priority,
                    json.dumps(merged.labels, ensure_ascii=True),
                    merged.due_at,
                    merged.parent_id,
                    json.dumps(merged.blockers, ensure_ascii=True),
                    merged.source,
                    merged.owner,
                    merged.owner_person_id,
                    json.dumps(merged.metadata, ensure_ascii=True, sort_keys=True),
                    merged.updated_at,
                    task_id,
                ),
            )
        return merged

    def list(
        self,
        *,
        status: TaskStatus | None = None,
        limit: int = 50,
    ) -> list[AgentTask]:
        sql = "SELECT * FROM agent_tasks"
        params: list[Any] = []
        if status:
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY updated_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [self._row_to_task(row) for row in rows]

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> AgentTask:
        return AgentTask(
            task_id=str(row["task_id"]),
            title=str(row["title"]),
            description=str(row["description"] or ""),
            status=str(row["status"]),
            priority=str(row["priority"]),
            labels=json.loads(row["labels_json"] or "[]"),
            due_at=row["due_at"],
            parent_id=row["parent_id"],
            blockers=json.loads(row["blockers_json"] or "[]"),
            source=str(row["source"] or "agent"),
            owner=str(row["owner"] or ""),
            owner_person_id=str(row["owner_person_id"] or "") or None,
            metadata=json.loads(row["metadata_json"] or "{}"),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )


__all__ = ["AgentTask", "AgentTaskStore", "TaskPriority", "TaskStatus", "TaskUpdate"]
