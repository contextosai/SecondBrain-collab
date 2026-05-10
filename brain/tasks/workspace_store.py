"""Persistence helpers for task workspaces."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.state.db import get_connection
from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, domain_migrations_dir, resolve_db_path

from .workspace_models import TaskWorkspaceRecord


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class TaskWorkspaceStore:
    """Read/write task workspace records in work.db."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = resolve_db_path(db_path, StateDatabase.WORK)
        run_migrations(self.db_path, migrations_dir=domain_migrations_dir(StateDatabase.WORK))

    def upsert(self, record: TaskWorkspaceRecord) -> TaskWorkspaceRecord:
        now = _utc_now()
        updated = record.model_copy(update={"updated_at": now})
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO task_workspaces (
                    workspace_id, task_graph_id, goal, workspace_path, artifact_root,
                    base_ref, branch, dry_run, status, permission_mode, sandbox_mode,
                    metadata_json, created_at, updated_at, released_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(workspace_id) DO UPDATE SET
                    task_graph_id = excluded.task_graph_id,
                    goal = excluded.goal,
                    workspace_path = excluded.workspace_path,
                    artifact_root = excluded.artifact_root,
                    base_ref = excluded.base_ref,
                    branch = excluded.branch,
                    dry_run = excluded.dry_run,
                    status = excluded.status,
                    permission_mode = excluded.permission_mode,
                    sandbox_mode = excluded.sandbox_mode,
                    metadata_json = excluded.metadata_json,
                    updated_at = excluded.updated_at,
                    released_at = excluded.released_at
                """,
                (
                    updated.workspace_id,
                    updated.task_graph_id,
                    updated.goal,
                    str(updated.workspace_path),
                    str(updated.artifact_root),
                    updated.base_ref,
                    updated.branch,
                    1 if updated.dry_run else 0,
                    updated.status,
                    updated.permission_mode,
                    updated.sandbox_mode,
                    json.dumps(updated.metadata, ensure_ascii=True, sort_keys=True),
                    updated.created_at,
                    updated.updated_at,
                    updated.released_at,
                ),
            )
        return updated

    def get(self, workspace_id: str) -> TaskWorkspaceRecord | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM task_workspaces WHERE workspace_id = ? LIMIT 1",
                (workspace_id,),
            ).fetchone()
        return _row_to_record(row) if row is not None else None

    def get_active_by_task_graph(self, task_graph_id: str) -> TaskWorkspaceRecord | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT * FROM task_workspaces
                WHERE task_graph_id = ? AND status = 'active'
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (task_graph_id,),
            ).fetchone()
        return _row_to_record(row) if row is not None else None

    def list(self, *, active_only: bool = False, limit: int = 100) -> list[TaskWorkspaceRecord]:
        query = "SELECT * FROM task_workspaces"
        params: list[Any] = []
        if active_only:
            query += " WHERE status = 'active'"
        query += " ORDER BY updated_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(query, tuple(params)).fetchall()
        return [_row_to_record(row) for row in rows]

    def record_event(
        self,
        *,
        workspace_id: str,
        task_graph_id: str,
        event_type: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO task_workspace_events (
                    workspace_id, task_graph_id, event_type, payload_json, created_at
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    workspace_id,
                    task_graph_id,
                    event_type,
                    json.dumps(payload or {}, ensure_ascii=True, sort_keys=True),
                    _utc_now(),
                ),
            )


def _row_to_record(row: sqlite3.Row) -> TaskWorkspaceRecord:
    return TaskWorkspaceRecord(
        workspace_id=str(row["workspace_id"]),
        task_graph_id=str(row["task_graph_id"]),
        goal=str(row["goal"] or ""),
        workspace_path=Path(str(row["workspace_path"])),
        artifact_root=Path(str(row["artifact_root"])),
        base_ref=str(row["base_ref"] or ""),
        branch=str(row["branch"]) if row["branch"] else None,
        dry_run=bool(row["dry_run"]),
        status=str(row["status"]),
        permission_mode=str(row["permission_mode"] or "ask"),
        sandbox_mode=str(row["sandbox_mode"] or "workspace-write"),
        metadata=json.loads(row["metadata_json"] or "{}"),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        released_at=str(row["released_at"]) if row["released_at"] else None,
    )
