"""Persistence for Indriya source registry and runtime state."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from brain.antahkarana.indriya.contracts import (
    ComputePolicy,
    IndriyaRunResult,
    IndriyaSourceState,
    SourceProfile,
)
from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, domain_migrations_dir, resolve_db_path
from brain.state.db import get_connection


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class IndriyaSourceStore:
    """Read/write source state for the Indriya control plane."""

    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
        run_migrations(
            self.db_path,
            migrations_dir=domain_migrations_dir(StateDatabase.KNOWLEDGE),
        )

    def sync_profiles(self, profiles: list[SourceProfile], *, compute: ComputePolicy) -> None:
        now = _utc_now()
        with get_connection(self.db_path) as conn:
            for profile in profiles:
                conn.execute(
                    """
                    INSERT INTO indriya_sources (
                        source_id, profile_id, enabled, display_name, source_kind,
                        config_json, compute_json, status, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'idle', ?, ?)
                    ON CONFLICT(profile_id) DO UPDATE SET
                        display_name = excluded.display_name,
                        source_kind = excluded.source_kind,
                        config_json = COALESCE(indriya_sources.config_json, excluded.config_json),
                        compute_json = COALESCE(indriya_sources.compute_json, excluded.compute_json),
                        updated_at = excluded.updated_at
                    """,  # noqa: E501
                    (
                        profile.profile_id,
                        profile.profile_id,
                        1 if profile.default_enabled else 0,
                        profile.display_name,
                        profile.source_kind,
                        json.dumps(profile.config, ensure_ascii=True),
                        compute.model_dump_json(),
                        now,
                        now,
                    ),
                )

    def list(self) -> list[IndriyaSourceState]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT source_id, profile_id, enabled, display_name, source_kind,
                       config_json, compute_json, status, last_run_at, last_success_at,
                       last_error, items_seen, items_ingested, created_at, updated_at
                FROM indriya_sources
                ORDER BY profile_id ASC
                """
            ).fetchall()
        return [self._row_to_state(row) for row in rows]

    def get(self, source_id: str) -> IndriyaSourceState | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT source_id, profile_id, enabled, display_name, source_kind,
                       config_json, compute_json, status, last_run_at, last_success_at,
                       last_error, items_seen, items_ingested, created_at, updated_at
                FROM indriya_sources
                WHERE source_id = ? OR profile_id = ?
                LIMIT 1
                """,
                (source_id, source_id),
            ).fetchone()
        return self._row_to_state(row) if row is not None else None

    def set_enabled(self, source_id: str, enabled: bool) -> IndriyaSourceState:
        now = _utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE indriya_sources
                SET enabled = ?, status = ?, updated_at = ?
                WHERE source_id = ? OR profile_id = ?
                """,
                (1 if enabled else 0, "idle" if enabled else "disabled", now, source_id, source_id),
            )
        state = self.get(source_id)
        if state is None:
            raise ValueError(f"Unknown Indriya source: {source_id}")
        return state

    def update_config(self, source_id: str, config: dict) -> IndriyaSourceState:
        state = self.get(source_id)
        if state is None:
            raise ValueError(f"Unknown Indriya source: {source_id}")
        merged = dict(state.config)
        merged.update(config)
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE indriya_sources
                SET config_json = ?, updated_at = ?
                WHERE source_id = ? OR profile_id = ?
                """,
                (json.dumps(merged, ensure_ascii=True), _utc_now(), source_id, source_id),
            )
        updated = self.get(source_id)
        if updated is None:
            raise RuntimeError("Failed to update Indriya source config")
        return updated

    def record_run(self, result: IndriyaRunResult) -> None:
        now = _utc_now()
        success = result.status in {"ok", "degraded"}
        error_text = "; ".join(error for error in result.errors if error) or None
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE indriya_sources
                SET status = ?,
                    last_run_at = ?,
                    last_success_at = CASE WHEN ? THEN ? ELSE last_success_at END,
                    last_error = ?,
                    items_seen = items_seen + ?,
                    items_ingested = items_ingested + ?,
                    updated_at = ?
                WHERE source_id = ? OR profile_id = ?
                """,
                (
                    result.status,
                    now,
                    1 if success else 0,
                    now,
                    error_text,
                    int(result.items_seen),
                    int(result.items_ingested),
                    now,
                    result.source_id,
                    result.source_id,
                ),
            )

    @staticmethod
    def _row_to_state(row: sqlite3.Row) -> IndriyaSourceState:
        return IndriyaSourceState(
            source_id=str(row["source_id"]),
            profile_id=str(row["profile_id"]),
            enabled=bool(row["enabled"]),
            display_name=str(row["display_name"]),
            source_kind=str(row["source_kind"]),
            config=json.loads(row["config_json"] or "{}"),
            compute=ComputePolicy.model_validate_json(row["compute_json"] or "{}"),
            status=str(row["status"] or "idle"),
            last_run_at=datetime.fromisoformat(row["last_run_at"]) if row["last_run_at"] else None,
            last_success_at=(
                datetime.fromisoformat(row["last_success_at"]) if row["last_success_at"] else None
            ),
            last_error=str(row["last_error"]) if row["last_error"] else None,
            items_seen=int(row["items_seen"] or 0),
            items_ingested=int(row["items_ingested"] or 0),
            created_at=datetime.fromisoformat(row["created_at"]) if row["created_at"] else None,
            updated_at=datetime.fromisoformat(row["updated_at"]) if row["updated_at"] else None,
        )
