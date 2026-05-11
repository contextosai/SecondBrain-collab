"""Persistence for integration registry records and sync runs."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.db import get_connection


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class IntegrationRecord:
    integration_id: str
    name: str
    integration_type: str
    status: str
    config: dict[str, Any]
    last_success_at: str | None = None
    last_error: str | None = None
    created_at: str | None = None
    updated_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "integration_id": self.integration_id,
            "name": self.name,
            "integration_type": self.integration_type,
            "status": self.status,
            "config": self.config,
            "last_success_at": self.last_success_at,
            "last_error": self.last_error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class IntegrationRunRecord:
    run_id: str
    integration_id: str
    trigger: str
    status: str
    started_at: str
    ended_at: str | None = None
    stats: dict[str, Any] | None = None
    error_text: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "integration_id": self.integration_id,
            "trigger": self.trigger,
            "status": self.status,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "stats": self.stats or {},
            "error_text": self.error_text,
        }


class IntegrationStore:
    """Read/write integration registry data."""

    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)

    def upsert(
        self,
        *,
        name: str,
        integration_type: str,
        status: str = "active",
        config: dict[str, Any] | None = None,
    ) -> IntegrationRecord:
        now = _utc_now()
        integration_id = f"int_{uuid4().hex[:12]}"
        payload = config or {}

        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO integrations (
                    integration_id, name, integration_type, status, config_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    integration_type = excluded.integration_type,
                    status = excluded.status,
                    config_json = excluded.config_json,
                    updated_at = excluded.updated_at
                """,  # noqa: E501
                (
                    integration_id,
                    name,
                    integration_type,
                    status,
                    json.dumps(payload, ensure_ascii=True),
                    now,
                    now,
                ),
            )
        result = self.get(name)
        if result is None:
            raise RuntimeError("Failed to persist integration record.")
        return result

    def get(self, identifier: str) -> IntegrationRecord | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT integration_id, name, integration_type, status, config_json,
                       last_success_at, last_error, created_at, updated_at
                FROM integrations
                WHERE integration_id = ? OR name = ?
                LIMIT 1
                """,
                (identifier, identifier),
            ).fetchone()
        if row is None:
            return None
        return _parse_integration_row(row)

    def list(
        self,
        *,
        integration_type: str | None = None,
        status: str | None = None,
        limit: int = 200,
    ) -> list[IntegrationRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if integration_type:
            clauses.append("integration_type = ?")
            params.append(integration_type)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))

        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT integration_id, name, integration_type, status, config_json,
                       last_success_at, last_error, created_at, updated_at
                FROM integrations
                {where}
                ORDER BY updated_at DESC, name ASC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [_parse_integration_row(row) for row in rows]

    def set_status(self, identifier: str, status: str) -> IntegrationRecord:
        record = self.get(identifier)
        if record is None:
            raise ValueError(f"Integration not found: {identifier}")
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE integrations
                SET status = ?, updated_at = ?
                WHERE integration_id = ?
                """,
                (status, _utc_now(), record.integration_id),
            )
        updated = self.get(record.integration_id)
        if updated is None:
            raise RuntimeError("Failed to update integration status.")
        return updated

    def update_config(self, identifier: str, patch: dict[str, Any]) -> IntegrationRecord:
        record = self.get(identifier)
        if record is None:
            raise ValueError(f"Integration not found: {identifier}")
        merged = dict(record.config)
        merged.update(patch)
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE integrations
                SET config_json = ?, updated_at = ?
                WHERE integration_id = ?
                """,
                (
                    json.dumps(merged, ensure_ascii=True),
                    _utc_now(),
                    record.integration_id,
                ),
            )
        updated = self.get(record.integration_id)
        if updated is None:
            raise RuntimeError("Failed to update integration config.")
        return updated

    def record_run_start(
        self,
        *,
        integration_id: str,
        trigger: str = "manual",
        status: str = "running",
    ) -> str:
        run_id = f"run_{uuid4().hex[:12]}"
        started_at = _utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO integration_runs (
                    run_id, integration_id, trigger, status, started_at
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (run_id, integration_id, trigger, status, started_at),
            )
        return run_id

    def record_run_complete(
        self,
        *,
        run_id: str,
        status: str,
        stats: dict[str, Any] | None = None,
        error_text: str | None = None,
    ) -> None:
        ended_at = _utc_now()
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT integration_id
                FROM integration_runs
                WHERE run_id = ?
                LIMIT 1
                """,
                (run_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"Integration run not found: {run_id}")
            integration_id = str(row["integration_id"])

            conn.execute(
                """
                UPDATE integration_runs
                SET status = ?, ended_at = ?, stats_json = ?, error_text = ?
                WHERE run_id = ?
                """,
                (
                    status,
                    ended_at,
                    json.dumps(stats or {}, ensure_ascii=True),
                    error_text,
                    run_id,
                ),
            )

            success_ts = ended_at if status in {"completed", "dry_run"} else None
            conn.execute(
                """
                UPDATE integrations
                SET last_success_at = COALESCE(?, last_success_at),
                    last_error = ?,
                    updated_at = ?
                WHERE integration_id = ?
                """,
                (
                    success_ts,
                    error_text,
                    ended_at,
                    integration_id,
                ),
            )

    def list_runs(
        self, integration_identifier: str, *, limit: int = 20
    ) -> list[IntegrationRunRecord]:
        record = self.get(integration_identifier)
        if record is None:
            raise ValueError(f"Integration not found: {integration_identifier}")
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT run_id, integration_id, trigger, status, started_at, ended_at, stats_json, error_text
                FROM integration_runs
                WHERE integration_id = ?
                ORDER BY started_at DESC, id DESC
                LIMIT ?
                """,  # noqa: E501
                (record.integration_id, max(1, int(limit))),
            ).fetchall()
        return [_parse_run_row(row) for row in rows]

    def count_runs(self, integration_identifier: str) -> int:
        record = self.get(integration_identifier)
        if record is None:
            raise ValueError(f"Integration not found: {integration_identifier}")
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT COUNT(*) AS count FROM integration_runs WHERE integration_id = ?",
                (record.integration_id,),
            ).fetchone()
        return int(row["count"]) if row is not None else 0

    def delete(self, identifier: str, *, delete_runs: bool = False) -> dict[str, Any]:
        record = self.get(identifier)
        if record is None:
            raise ValueError(f"Integration not found: {identifier}")

        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT COUNT(*) AS count FROM integration_runs WHERE integration_id = ?",
                (record.integration_id,),
            ).fetchone()
            run_count = int(row["count"]) if row is not None else 0
            if run_count > 0 and not delete_runs:
                raise ValueError(
                    f"Integration has {run_count} run(s). Re-run with delete_runs=True to remove history first."  # noqa: E501
                )

            runs_deleted = 0
            if run_count > 0 and delete_runs:
                deleted = conn.execute(
                    "DELETE FROM integration_runs WHERE integration_id = ?",
                    (record.integration_id,),
                )
                runs_deleted = max(0, int(deleted.rowcount or 0))

            deleted_integration = conn.execute(
                "DELETE FROM integrations WHERE integration_id = ?",
                (record.integration_id,),
            )
            if int(deleted_integration.rowcount or 0) != 1:
                raise RuntimeError("Failed to delete integration record.")

        return {
            "integration": record.to_dict(),
            "run_count_before_delete": run_count,
            "runs_deleted": runs_deleted,
            "deleted": True,
        }

    def cleanup_runs(
        self,
        *,
        older_than_iso: str | None = None,
        status: str | None = None,
        integration_identifier: str | None = None,
        orphan_only: bool = False,
        include_running: bool = False,
        limit: int = 500,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        clauses: list[str] = []
        params: list[Any] = []

        if not include_running:
            clauses.append("r.status != ?")
            params.append("running")
        if status:
            clauses.append("r.status = ?")
            params.append(status)
        if older_than_iso:
            clauses.append("COALESCE(r.ended_at, r.started_at) < ?")
            params.append(older_than_iso)
        if integration_identifier:
            record = self.get(integration_identifier)
            if record is None:
                raise ValueError(f"Integration not found: {integration_identifier}")
            clauses.append("r.integration_id = ?")
            params.append(record.integration_id)
        if orphan_only:
            clauses.append("i.integration_id IS NULL")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        capped_limit = max(1, int(limit))

        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT r.id, r.run_id, r.integration_id, r.status, r.started_at, r.ended_at
                FROM integration_runs r
                LEFT JOIN integrations i ON i.integration_id = r.integration_id
                {where_sql}
                ORDER BY COALESCE(r.ended_at, r.started_at) ASC, r.id ASC
                LIMIT ?
                """,
                tuple([*params, capped_limit]),
            ).fetchall()

            candidates = [dict(row) for row in rows]
            if dry_run or not candidates:
                return {
                    "candidate_count": len(candidates),
                    "removed_count": 0,
                    "dry_run": bool(dry_run),
                    "candidates": candidates,
                }

            ids = [int(item["id"]) for item in candidates]
            placeholders = ",".join("?" for _ in ids)
            deleted = conn.execute(
                f"DELETE FROM integration_runs WHERE id IN ({placeholders})",
                tuple(ids),
            )
            removed_count = max(0, int(deleted.rowcount or 0))

        return {
            "candidate_count": len(candidates),
            "removed_count": removed_count,
            "dry_run": False,
            "candidates": candidates,
        }


def _parse_integration_row(row: sqlite3.Row) -> IntegrationRecord:
    return IntegrationRecord(
        integration_id=str(row["integration_id"]),
        name=str(row["name"]),
        integration_type=str(row["integration_type"]),
        status=str(row["status"]),
        config=_safe_json_object(row["config_json"]),
        last_success_at=row["last_success_at"],
        last_error=row["last_error"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _parse_run_row(row: sqlite3.Row) -> IntegrationRunRecord:
    return IntegrationRunRecord(
        run_id=str(row["run_id"]),
        integration_id=str(row["integration_id"]),
        trigger=str(row["trigger"]),
        status=str(row["status"]),
        started_at=str(row["started_at"]),
        ended_at=row["ended_at"],
        stats=_safe_json_object(row["stats_json"]),
        error_text=row["error_text"],
    )


def _safe_json_object(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}
