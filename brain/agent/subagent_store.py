"""SQLite persistence for delegated sub-agent runs."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, domain_migrations_dir, resolve_db_path
from brain.state.db import get_connection


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SubAgentStore:
    """Persist and query sub-agent snapshots across process boundaries."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
        run_migrations(self.db_path, migrations_dir=domain_migrations_dir(StateDatabase.RUNTIME))

    def upsert_snapshot(self, snapshot: dict[str, Any], *, event_type: str = "") -> dict[str, Any]:
        agent_id = str(snapshot.get("agent_id") or "").strip()
        if not agent_id:
            raise ValueError("Sub-agent snapshot is missing agent_id")
        config = dict(snapshot.get("config") or {})
        now = _utc_now()
        with get_connection(self.db_path) as conn:
            existing = conn.execute(
                """
                SELECT created_at FROM subagent_runs
                WHERE agent_id = ?
                LIMIT 1
                """,
                (agent_id,),
            ).fetchone()
            created_at = str(existing[0]) if existing and existing[0] else now
            conn.execute(
                """
                INSERT INTO subagent_runs (
                    agent_id, parent_session_id, parent_run_id, name, task, agent_type, lane,
                    status, config_json, result_json, output, error, duration_ms, last_event_type,
                    created_at, updated_at, started_at, completed_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(agent_id) DO UPDATE SET
                    parent_session_id=excluded.parent_session_id,
                    parent_run_id=excluded.parent_run_id,
                    name=excluded.name,
                    task=excluded.task,
                    agent_type=excluded.agent_type,
                    lane=excluded.lane,
                    status=excluded.status,
                    config_json=excluded.config_json,
                    result_json=excluded.result_json,
                    output=excluded.output,
                    error=excluded.error,
                    duration_ms=excluded.duration_ms,
                    last_event_type=excluded.last_event_type,
                    updated_at=excluded.updated_at,
                    started_at=excluded.started_at,
                    completed_at=excluded.completed_at
                """,
                (
                    agent_id,
                    str(snapshot.get("parent_session_id") or "") or None,
                    str(snapshot.get("parent_run_id") or "") or None,
                    str(config.get("name") or ""),
                    str(snapshot.get("task") or ""),
                    str(config.get("agent_type") or ""),
                    str(config.get("lane") or ""),
                    str(snapshot.get("status") or ""),
                    json.dumps(config, ensure_ascii=True, sort_keys=True),
                    json.dumps(snapshot, ensure_ascii=True, sort_keys=True),
                    str(snapshot.get("output") or "") or None,
                    str(snapshot.get("error") or "") or None,
                    int(snapshot.get("duration_ms") or 0),
                    str(event_type or snapshot.get("event_type") or ""),
                    created_at,
                    now,
                    str(snapshot.get("started_at") or "") or None,
                    str(snapshot.get("completed_at") or "") or None,
                ),
            )
        return snapshot

    def list(
        self,
        *,
        parent_session_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        query = "SELECT result_json FROM subagent_runs"
        clauses: list[str] = []
        params: list[Any] = []
        if parent_session_id:
            clauses.append("parent_session_id = ?")
            params.append(parent_session_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY updated_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(query, tuple(params)).fetchall()
        payloads: list[dict[str, Any]] = []
        for row in rows:
            try:
                payload = json.loads(str(row["result_json"] or "{}"))
            except json.JSONDecodeError:
                payload = {}
            if isinstance(payload, dict):
                payloads.append(payload)
        return payloads
