"""SQLite store for persisted quality-harness pipeline state."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Sequence
from uuid import uuid4

from brain.db.connection import get_connection

from .harness_models import (
    HarnessAnalysisEntry,
    HarnessCandidate,
    HarnessFileRecord,
    HarnessFinding,
    HarnessPipelineRun,
    HarnessPipelineStage,
    HarnessPipelineStatus,
    utc_now,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS quality_harness_runs (
    run_id TEXT PRIMARY KEY,
    stage TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    started_at TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT,
    config_json TEXT NOT NULL DEFAULT '{}',
    stats_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_quality_harness_runs_stage_status
ON quality_harness_runs(stage, status, started_at DESC);

CREATE TABLE IF NOT EXISTS quality_harness_file_records (
    path TEXT PRIMARY KEY,
    file_hash TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    candidates_json TEXT NOT NULL DEFAULT '[]',
    findings_json TEXT NOT NULL DEFAULT '[]',
    analysis_history_json TEXT NOT NULL DEFAULT '[]',
    git_info_json TEXT NOT NULL DEFAULT '{}',
    locked_by_run_id TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_quality_harness_file_records_status
ON quality_harness_file_records(status, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_quality_harness_file_records_lock
ON quality_harness_file_records(locked_by_run_id);
"""


def loads_json(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


def dumps_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True)


class HarnessPipelineStore:
    """SQLite persistence for quality-harness pipeline records."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.ensure_schema()

    def ensure_schema(self) -> None:
        with get_connection(self.db_path) as conn:
            conn.executescript(SCHEMA_SQL)

    def start_run(
        self,
        stage: HarnessPipelineStage,
        *,
        config: dict[str, Any] | None = None,
    ) -> HarnessPipelineRun:
        run = HarnessPipelineRun(
            run_id=f"harness:{stage}:{uuid4().hex[:12]}",
            stage=stage,
            status="running",
            config=config or {},
        )
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO quality_harness_runs (
                    run_id, stage, status, started_at, config_json, stats_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    run.run_id,
                    run.stage,
                    run.status,
                    run.started_at,
                    dumps_json(run.config),
                    dumps_json(run.stats),
                ),
            )
        return run

    def finish_run(
        self,
        run: HarnessPipelineRun,
        *,
        status: HarnessPipelineStatus,
        stats: dict[str, Any],
    ) -> HarnessPipelineRun:
        finished = run.model_copy(
            update={"status": status, "finished_at": utc_now(), "stats": stats}
        )
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE quality_harness_runs
                SET status = ?, finished_at = ?, stats_json = ?
                WHERE run_id = ?
                """,
                (
                    finished.status,
                    finished.finished_at,
                    dumps_json(finished.stats),
                    finished.run_id,
                ),
            )
        return finished

    def upsert_record(self, record: HarnessFileRecord) -> None:
        payload = record.model_copy(update={"updated_at": utc_now()})
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO quality_harness_file_records (
                    path, file_hash, status, candidates_json, findings_json,
                    analysis_history_json, git_info_json, locked_by_run_id, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    file_hash=excluded.file_hash,
                    status=excluded.status,
                    candidates_json=excluded.candidates_json,
                    findings_json=excluded.findings_json,
                    analysis_history_json=excluded.analysis_history_json,
                    git_info_json=excluded.git_info_json,
                    locked_by_run_id=excluded.locked_by_run_id,
                    updated_at=excluded.updated_at
                """,
                (
                    payload.path,
                    payload.file_hash,
                    payload.status,
                    dumps_json([item.model_dump(mode="json") for item in payload.candidates]),
                    dumps_json([item.model_dump(mode="json") for item in payload.findings]),
                    dumps_json([item.model_dump(mode="json") for item in payload.analysis_history]),
                    dumps_json(payload.git_info),
                    payload.locked_by_run_id,
                    payload.updated_at,
                ),
            )

    def get_record(self, path: str) -> HarnessFileRecord | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT *
                FROM quality_harness_file_records
                WHERE path = ?
                LIMIT 1
                """,
                (path,),
            ).fetchone()
        return record_from_row(dict(row)) if row else None

    def list_records(
        self,
        *,
        status: str | None = None,
        paths: Sequence[str] | None = None,
        limit: int | None = None,
    ) -> list[HarnessFileRecord]:
        query = "SELECT * FROM quality_harness_file_records"
        params: list[Any] = []
        clauses: list[str] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if paths:
            placeholders = ", ".join("?" for _ in paths)
            clauses.append(f"path IN ({placeholders})")
            params.extend(paths)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY updated_at DESC, path ASC"
        if limit is not None:
            query += " LIMIT ?"
            params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(query, tuple(params)).fetchall()
        return [record_from_row(dict(row)) for row in rows]

    def list_runs(self, *, limit: int = 20) -> list[HarnessPipelineRun]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT *
                FROM quality_harness_runs
                ORDER BY started_at DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
        return [run_from_row(dict(row)) for row in rows]


def record_from_row(row: dict[str, Any]) -> HarnessFileRecord:
    return HarnessFileRecord(
        path=str(row.get("path") or ""),
        file_hash=str(row.get("file_hash") or ""),
        status=str(row.get("status") or "pending"),  # type: ignore[arg-type]
        candidates=[
            HarnessCandidate.model_validate(item)
            for item in loads_json(row.get("candidates_json"), [])
            if isinstance(item, dict)
        ],
        findings=[
            HarnessFinding.model_validate(item)
            for item in loads_json(row.get("findings_json"), [])
            if isinstance(item, dict)
        ],
        analysis_history=[
            HarnessAnalysisEntry.model_validate(item)
            for item in loads_json(row.get("analysis_history_json"), [])
            if isinstance(item, dict)
        ],
        git_info=dict(loads_json(row.get("git_info_json"), {})),
        locked_by_run_id=str(row.get("locked_by_run_id") or "") or None,
        updated_at=str(row.get("updated_at") or utc_now()),
    )


def run_from_row(row: dict[str, Any]) -> HarnessPipelineRun:
    return HarnessPipelineRun(
        run_id=str(row.get("run_id") or ""),
        stage=str(row.get("stage") or "scan"),  # type: ignore[arg-type]
        status=str(row.get("status") or "pending"),  # type: ignore[arg-type]
        started_at=str(row.get("started_at") or utc_now()),
        finished_at=str(row.get("finished_at") or "") or None,
        config=dict(loads_json(row.get("config_json"), {})),
        stats=dict(loads_json(row.get("stats_json"), {})),
    )
