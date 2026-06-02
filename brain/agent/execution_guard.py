"""Closed-loop SQL execution guard with anomaly detection and correction memory."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from brain.agent.correction_memory import persist_corrections, store_correction
from brain.agent.file_preview import preview_file as preview_file_impl
from brain.agent.sql_anomaly import (
    anomaly_payload,
    detect_anomalies,
    recover_from_anomalies,
    recover_from_error,
)
from brain.agent.sql_connection import open_query_connection
from brain.agent.sql_introspection import (
    inspect_table,
)
from brain.agent.sql_introspection import (
    validate_join_keys as validate_join_keys_impl,
)
from brain.config import Settings, get_settings
from brain.kernel import RunContext
from brain.kernel.sql_safety import (
    QueryTimedOut,
    extract_sql_shape,
    is_read_only_sql,
    query_deadline,
)

DEFAULT_QUERY_TIMEOUT_S = 30.0


class ExecutionGuard:
    """Execute SQLite queries with deterministic safeguards and recovery attempts."""

    def __init__(
        self,
        *,
        db_path: Path,
        settings: Settings | None = None,
    ):
        self.db_path = Path(db_path)
        self.settings = settings or get_settings()

    def execute_query(
        self,
        *,
        sql: str,
        db_path: Path | None = None,
        detect_and_recover: bool = True,
        run_ctx: RunContext | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        if run_ctx is not None and not run_ctx.budget.claim_tool_call():
            return {"status": "error", "error": "Budget exceeded", "error_code": "budget_exceeded"}
        query = str(sql or "").strip()
        if not query:
            return {"status": "error", "error": "SQL query is empty", "error_code": "invalid_sql"}

        verdict = is_read_only_sql(query)
        if not verdict.safe:
            return {
                "status": "error",
                "error": f"SQL rejected: {verdict.reason}",
                "error_code": "unsafe_sql" if verdict.verifiable else "unverifiable_sql",
                "sql": query,
            }

        resolved_db_path = (Path(db_path) if db_path else self.db_path).resolve()
        current_sql = query
        corrections: list[dict[str, Any]] = []
        assumptions: list[str] = []
        effective_timeout = timeout_s if timeout_s is not None else DEFAULT_QUERY_TIMEOUT_S

        for attempt in range(1, 4):
            try:
                columns, rows = self._run_sql(
                    resolved_db_path, current_sql, timeout_s=effective_timeout
                )
                anomalies = detect_anomalies(current_sql, columns, rows)
                if detect_and_recover and anomalies:
                    recovered_sql = recover_from_anomalies(current_sql, anomalies)
                    if recovered_sql and recovered_sql != current_sql:
                        corrections.append(
                            {
                                "attempt": attempt,
                                "reason": anomalies[0].kind,
                                "action": "rewrite_sql",
                                "from_sql": current_sql,
                                "to_sql": recovered_sql,
                            }
                        )
                        assumptions.append(
                            f"Auto-corrected query for anomaly '{anomalies[0].kind}'"
                        )
                        current_sql = recovered_sql
                        continue

                self._persist_corrections(corrections)
                return {
                    "status": "ok",
                    "sql": current_sql,
                    "columns": columns,
                    "rows": rows,
                    "anomalies": [anomaly_payload(item) for item in anomalies],
                    "corrections": corrections,
                    "assumptions": assumptions,
                    "sql_shape": extract_sql_shape(current_sql).to_dict(),
                }
            except QueryTimedOut as exc:
                # Timeouts are not the kind of failure anomaly recovery can
                # fix — the SQL is structurally valid but expensive. Surface
                # immediately so the caller can tighten the query, not loop
                # rewriting it.
                self._persist_corrections(corrections)
                return {
                    "status": "error",
                    "error": str(exc),
                    "error_code": "query_timeout",
                    "sql": current_sql,
                    "elapsed_s": round(exc.elapsed_s, 3),
                    "limit_s": exc.limit_s,
                    "corrections": corrections,
                }
            except sqlite3.Error as exc:
                error_text = str(exc)
                error_code = "sqlite_operational_error"
                if not detect_and_recover:
                    return {
                        "status": "error",
                        "error": error_text,
                        "error_code": error_code,
                        "corrections": corrections,
                    }

                recovered_sql = recover_from_error(current_sql, error_text, resolved_db_path)
                if recovered_sql and recovered_sql != current_sql:
                    corrections.append(
                        {
                            "attempt": attempt,
                            "reason": "sqlite_error",
                            "error": error_text,
                            "action": "rewrite_sql",
                            "from_sql": current_sql,
                            "to_sql": recovered_sql,
                        }
                    )
                    assumptions.append("Auto-corrected SQL after SQLite error")
                    current_sql = recovered_sql
                    continue

                return {
                    "status": "error",
                    "error": error_text,
                    "error_code": error_code,
                    "corrections": corrections,
                }

        return {
            "status": "error",
            "error": "Failed to execute query after recovery attempts",
            "error_code": "recovery_exhausted",
            "corrections": corrections,
        }

    def inspect_data(
        self,
        *,
        source: str,
        db_path: Path | None = None,
        sample_limit: int = 5,
        run_ctx: RunContext | None = None,
    ) -> dict[str, Any]:
        if run_ctx is not None and not run_ctx.budget.claim_tool_call():
            return {"status": "error", "error": "Budget exceeded", "error_code": "budget_exceeded"}
        resolved_db_path = Path(db_path) if db_path else self.db_path
        return inspect_table(resolved_db_path, source, sample_limit=sample_limit)

    def preview_file(
        self,
        *,
        path: str,
        lines: int = 40,
        allowed_roots: list[str] | None = None,
    ) -> dict[str, Any]:
        roots = allowed_roots or list(self.settings.allowed_file_roots)
        return preview_file_impl(path, allowed_roots=roots, lines=lines)

    def validate_join_keys(
        self,
        *,
        a: str,
        b: str,
        db_path: Path | None = None,
    ) -> dict[str, Any]:
        resolved_db_path = Path(db_path) if db_path else self.db_path
        return validate_join_keys_impl(resolved_db_path, a, b)

    def store_correction_memory(self, *, content: str) -> bool:
        return store_correction(self.db_path, content=content)

    def _run_sql(
        self,
        db_path: Path,
        sql: str,
        *,
        timeout_s: float = DEFAULT_QUERY_TIMEOUT_S,
    ) -> tuple[list[str], list[dict[str, Any]]]:
        with open_query_connection(db_path, sql=sql) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = ON")
            with query_deadline(conn, timeout_s):
                cursor = conn.execute(sql)
                rows: list[sqlite3.Row]
                if cursor.description is None:
                    return [], []
                rows = cursor.fetchmany(5000)
                columns = [str(col[0]) for col in cursor.description]
        return columns, [dict(row) for row in rows]

    def _persist_corrections(self, corrections: list[dict[str, Any]]) -> None:
        persist_corrections(self.db_path, corrections)


__all__ = ["ExecutionGuard"]
