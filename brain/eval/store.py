"""Persistence helpers for shared eval runs stored in work.db."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.state.db import get_connection
from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, resolve_db_path


class EvalStore:
    """Thin wrapper over eval_runs / eval_cases / eval_failures."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = resolve_db_path(db_path, StateDatabase.WORK)
        run_migrations(self.db_path)

    def start_run(self, *, suite: str) -> str:
        eval_run_id = f"eval_{uuid4().hex[:10]}"
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO eval_runs (eval_run_id, suite, status, started_at, summary_json)
                VALUES (?, ?, ?, datetime('now'), '{}')
                """,
                (eval_run_id, suite, "running"),
            )
        return eval_run_id

    def record_case(
        self,
        *,
        eval_run_id: str,
        case_id: str,
        status: str,
        expected: dict[str, Any],
        actual: dict[str, Any],
        metrics: dict[str, Any],
        reason: str = "",
        record_failure: bool | None = None,
    ) -> None:
        should_record_failure = status != "passed" if record_failure is None else record_failure
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO eval_cases (
                    eval_run_id, case_id, status, expected_json, actual_json, metrics_json
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    eval_run_id,
                    case_id,
                    status,
                    json.dumps(expected, ensure_ascii=True, sort_keys=True),
                    json.dumps(actual, ensure_ascii=True, sort_keys=True),
                    json.dumps(metrics, ensure_ascii=True, sort_keys=True),
                ),
            )
            if should_record_failure:
                conn.execute(
                    """
                    INSERT INTO eval_failures (eval_run_id, case_id, reason, detail_json)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        eval_run_id,
                        case_id,
                        reason or "artifact evaluation failed",
                        json.dumps(actual, ensure_ascii=True, sort_keys=True),
                    ),
                )

    def finish_run(self, *, eval_run_id: str, status: str, summary: dict[str, Any]) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE eval_runs
                SET status = ?, finished_at = datetime('now'), summary_json = ?
                WHERE eval_run_id = ?
                """,
                (status, json.dumps(summary, ensure_ascii=True, sort_keys=True), eval_run_id),
            )

    def latest_run(self, *, suite_prefix: str = "artifact") -> dict[str, Any] | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            run = conn.execute(
                """
                SELECT eval_run_id, suite, status, started_at, finished_at, summary_json
                FROM eval_runs
                WHERE suite LIKE ?
                ORDER BY started_at DESC
                LIMIT 1
                """,
                (f"{suite_prefix}%",),
            ).fetchone()
            if run is None:
                return None
            cases = conn.execute(
                """
                SELECT case_id, status, expected_json, actual_json, metrics_json
                FROM eval_cases
                WHERE eval_run_id = ?
                ORDER BY id ASC
                """,
                (run["eval_run_id"],),
            ).fetchall()
        return {
            "eval_run_id": str(run["eval_run_id"]),
            "suite": str(run["suite"]),
            "status": str(run["status"]),
            "started_at": str(run["started_at"]),
            "finished_at": str(run["finished_at"]) if run["finished_at"] else None,
            "summary": json.loads(run["summary_json"] or "{}"),
            "cases": [
                {
                    "case_id": str(case["case_id"]),
                    "status": str(case["status"]),
                    "expected": json.loads(case["expected_json"] or "{}"),
                    "actual": json.loads(case["actual_json"] or "{}"),
                    "metrics": json.loads(case["metrics_json"] or "{}"),
                }
                for case in cases
            ],
        }
