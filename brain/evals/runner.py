"""Golden eval harness that compares result sets (not SQL text)."""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from brain.evals.graders import evaluate_assertions, rowset_match, schema_match
from brain.state.db import get_connection
from brain.db.topology import StateDatabase, TABLES_BY_DB, resolve_db_path


class GoldenCase(BaseModel):
    id: str
    question: str = ""
    candidate_sql: str = ""
    expected_sql: str | None = None
    expected_assertions: list[str] = Field(default_factory=list)
    expected_artifact: str | None = None
    tolerance: float = 0.0


@dataclass(frozen=True)
class EvalCaseResult:
    case_id: str
    status: str
    reason: str
    metrics: dict[str, Any]
    expected: dict[str, Any]
    actual: dict[str, Any]


@dataclass(frozen=True)
class EvalRunResult:
    eval_run_id: str
    suite: str
    status: str
    total: int
    passed: int
    failed: int
    cases: list[EvalCaseResult]


class EvalHarnessRunner:
    """Run result-based evals from golden YAML/JSON case definitions."""

    def __init__(
        self,
        *,
        db_path: Path,
        goldens_dir: Path,
    ):
        self.state_path = Path(db_path)
        self.db_path = resolve_db_path(db_path, StateDatabase.WORK)
        self.goldens_dir = Path(goldens_dir)

    def run(self, *, suite: str = "goldens") -> EvalRunResult:
        eval_run_id = f"eval_{uuid.uuid4().hex[:10]}"
        cases = self._load_cases()

        self._insert_eval_run(eval_run_id=eval_run_id, suite=suite, status="running")

        case_results: list[EvalCaseResult] = []
        failed = 0

        for case in cases:
            result = self._run_case(case)
            case_results.append(result)
            if result.status != "passed":
                failed += 1
            self._insert_eval_case(eval_run_id, result)
            if result.status != "passed":
                self._insert_eval_failure(eval_run_id, result)

        total = len(case_results)
        passed = total - failed
        status = "passed" if failed == 0 else "failed"

        summary = {
            "total": total,
            "passed": passed,
            "failed": failed,
        }
        self._finish_eval_run(eval_run_id, status=status, summary=summary)

        return EvalRunResult(
            eval_run_id=eval_run_id,
            suite=suite,
            status=status,
            total=total,
            passed=passed,
            failed=failed,
            cases=case_results,
        )

    def _run_case(self, case: GoldenCase) -> EvalCaseResult:
        candidate_sql = case.candidate_sql.strip()
        if not candidate_sql:
            return EvalCaseResult(
                case_id=case.id,
                status="failed",
                reason="candidate_sql is required",
                metrics={},
                expected={},
                actual={},
            )

        try:
            actual_columns, actual_rows = self._query(candidate_sql)
        except sqlite3.Error as exc:
            return EvalCaseResult(
                case_id=case.id,
                status="failed",
                reason=f"candidate_sql failed: {exc}",
                metrics={},
                expected={},
                actual={"error": str(exc)},
            )

        expected_columns: list[str] = []
        expected_rows: list[dict[str, Any]] = []
        if case.expected_sql:
            try:
                expected_columns, expected_rows = self._query(case.expected_sql)
            except sqlite3.Error as exc:
                return EvalCaseResult(
                    case_id=case.id,
                    status="failed",
                    reason=f"expected_sql failed: {exc}",
                    metrics={},
                    expected={"error": str(exc)},
                    actual={"columns": actual_columns, "rows": actual_rows},
                )
        else:
            expected_columns = list(actual_columns)
            expected_rows = list(actual_rows)

        schema_ok, schema_reason = schema_match(expected_columns, actual_columns)
        row_ok, row_reason = rowset_match(
            expected_rows,
            actual_rows,
            numeric_tolerance=max(0.0, float(case.tolerance)),
        )
        assertion_ok, assertion_failures = evaluate_assertions(
            actual_rows, case.expected_assertions, columns=actual_columns
        )

        metrics = {
            "schema_ok": schema_ok,
            "rowset_ok": row_ok,
            "assertion_ok": assertion_ok,
            "actual_rowcount": len(actual_rows),
            "expected_rowcount": len(expected_rows),
        }

        if schema_ok and row_ok and assertion_ok:
            return EvalCaseResult(
                case_id=case.id,
                status="passed",
                reason="ok",
                metrics=metrics,
                expected={"columns": expected_columns, "rows": expected_rows},
                actual={"columns": actual_columns, "rows": actual_rows},
            )

        reasons = [
            reason
            for reason in [schema_reason, row_reason]
            if reason and reason != "schema match" and reason != "rowset match"
        ]
        if assertion_failures:
            reasons.append("assertions failed: " + "; ".join(assertion_failures))

        return EvalCaseResult(
            case_id=case.id,
            status="failed",
            reason=" | ".join(reasons) if reasons else "evaluation failed",
            metrics=metrics,
            expected={"columns": expected_columns, "rows": expected_rows},
            actual={"columns": actual_columns, "rows": actual_rows},
        )

    def _query(self, sql: str) -> tuple[list[str], list[dict[str, Any]]]:
        if "sqlite_master" in str(sql or "").lower():
            return self._query_primary_db(sql)
        with sqlite3.connect(":memory:") as conn:
            conn.row_factory = sqlite3.Row
            self._attach_query_domains(conn)
            cursor = conn.execute(sql)
            if cursor.description is None:
                conn.commit()
                return [], []
            columns = [str(item[0]) for item in cursor.description]
            rows = [dict(row) for row in cursor.fetchall()]
        return columns, rows

    def _query_primary_db(self, sql: str) -> tuple[list[str], list[dict[str, Any]]]:
        with sqlite3.connect(str(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(sql)
            if cursor.description is None:
                conn.commit()
                return [], []
            columns = [str(item[0]) for item in cursor.description]
            rows = [dict(row) for row in cursor.fetchall()]
        return columns, rows

    def _attach_query_domains(self, conn: sqlite3.Connection) -> None:
        schema_names = {
            StateDatabase.RUNTIME: "runtime_db",
            StateDatabase.MEMORY: "memory_db",
            StateDatabase.KNOWLEDGE: "knowledge_db",
            StateDatabase.WORK: "work_db",
            StateDatabase.TRAVEL: "travel_db",
        }
        for db, schema_name in schema_names.items():
            db_file = resolve_db_path(self.state_path, db)
            if not db_file.exists():
                continue
            conn.execute(f"ATTACH DATABASE ? AS {schema_name}", (str(db_file),))
            existing_tables = {
                str(row[0])
                for row in conn.execute(
                    f"""
                    SELECT name
                    FROM {schema_name}.sqlite_master
                    WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                    """
                ).fetchall()
            }
            for table_name in TABLES_BY_DB[db]:
                if table_name not in existing_tables:
                    continue
                conn.execute(f'DROP VIEW IF EXISTS temp."{table_name}"')
                conn.execute(
                    f'CREATE TEMP VIEW "{table_name}" AS SELECT * FROM {schema_name}."{table_name}"'
                )

    def _load_cases(self) -> list[GoldenCase]:
        if not self.goldens_dir.exists():
            return []

        files = sorted(
            [
                path
                for path in self.goldens_dir.iterdir()
                if path.is_file() and path.suffix.lower() in {".yaml", ".yml", ".json"}
            ],
            key=lambda path: path.name,
        )
        out: list[GoldenCase] = []
        for path in files:
            text = path.read_text(encoding="utf-8")
            if path.suffix.lower() in {".yaml", ".yml"}:
                payload = yaml.safe_load(text) or {}
            else:
                payload = json.loads(text)
            if not isinstance(payload, dict):
                continue
            out.append(GoldenCase.model_validate(payload))
        return out

    def _insert_eval_run(self, eval_run_id: str, *, suite: str, status: str) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO eval_runs (eval_run_id, suite, status, started_at, summary_json)
                VALUES (?, ?, ?, datetime('now'), '{}')
                """,
                (eval_run_id, suite, status),
            )

    def _finish_eval_run(self, eval_run_id: str, *, status: str, summary: dict[str, Any]) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE eval_runs
                SET status = ?, finished_at = datetime('now'), summary_json = ?
                WHERE eval_run_id = ?
                """,
                (status, json.dumps(summary, ensure_ascii=True, sort_keys=True), eval_run_id),
            )

    def _insert_eval_case(self, eval_run_id: str, result: EvalCaseResult) -> None:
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
                    result.case_id,
                    result.status,
                    json.dumps(result.expected, ensure_ascii=True, sort_keys=True),
                    json.dumps(result.actual, ensure_ascii=True, sort_keys=True),
                    json.dumps(result.metrics, ensure_ascii=True, sort_keys=True),
                ),
            )

    def _insert_eval_failure(self, eval_run_id: str, result: EvalCaseResult) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO eval_failures (eval_run_id, case_id, reason, detail_json)
                VALUES (?, ?, ?, ?)
                """,
                (
                    eval_run_id,
                    result.case_id,
                    result.reason,
                    json.dumps(result.metrics, ensure_ascii=True, sort_keys=True),
                ),
            )


__all__ = ["EvalHarnessRunner", "EvalRunResult", "GoldenCase"]
