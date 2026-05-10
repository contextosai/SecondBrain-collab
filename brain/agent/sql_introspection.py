"""Table-level SQL introspection helpers.

Extracted from ExecutionGuard. Two public entry points:

* :func:`inspect_table` — schema, rowcount, and a sample of rows.
* :func:`validate_join_keys` — compare two ``table.column`` keys and
  surface null-ratio, distinct-ratio, and potential join-miss warnings.

Both use :func:`brain.agent.sql_connection.open_query_connection`. They
don't touch the budget or correction memory; ExecutionGuard keeps those.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

from brain.agent.sql_connection import open_query_connection

_IDENTIFIER_PATTERN = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


def parse_table_key(value: str) -> tuple[str, str] | None:
    text = str(value or "").strip()
    if "." not in text:
        return None
    table, key = text.split(".", 1)
    table = table.strip()
    key = key.strip()
    if not table or not key:
        return None
    return table, key


def table_key_stats(db_path: Path, table: str, key: str) -> dict[str, Any]:
    with open_query_connection(db_path, table=table) as conn:
        cursor = conn.execute(
            f"""
            SELECT
                COUNT(*) AS rowcount,
                COUNT(DISTINCT {key}) AS distinct_count,
                SUM(CASE WHEN {key} IS NULL THEN 1 ELSE 0 END) AS null_count
            FROM {table}
            """
        )
        row = cursor.fetchone()

    rowcount = int(row[0] or 0)
    distinct_count = int(row[1] or 0)
    null_count = int(row[2] or 0)
    return {
        "table": table,
        "key": key,
        "rowcount": rowcount,
        "distinct_count": distinct_count,
        "null_count": null_count,
        "distinct_ratio": round(distinct_count / rowcount, 4) if rowcount else 0.0,
        "null_ratio": round(null_count / rowcount, 4) if rowcount else 0.0,
    }


def inspect_table(
    db_path: Path,
    source: str,
    *,
    sample_limit: int = 5,
) -> dict[str, Any]:
    table = str(source or "").strip()
    if not table:
        return {"status": "error", "error": "source is required"}
    if not _IDENTIFIER_PATTERN.match(table):
        return {"status": "error", "error": f"Invalid table name: {table}"}

    limit = max(1, min(int(sample_limit), 30))
    resolved = Path(db_path).resolve()

    try:
        with open_query_connection(resolved, table=table) as conn:
            conn.row_factory = sqlite3.Row
            columns = conn.execute("PRAGMA table_info(" + table + ")").fetchall()
            if not columns:
                return {"status": "error", "error": f"Table not found: {table}"}

            column_defs = [
                {
                    "name": str(row[1]),
                    "type": str(row[2] or ""),
                    "nullable": not bool(int(row[3] or 0)),
                    "pk": bool(int(row[5] or 0)),
                }
                for row in columns
            ]
            rowcount = int(conn.execute("SELECT COUNT(*) FROM " + table).fetchone()[0] or 0)
            sample_rows = conn.execute(
                "SELECT * FROM " + table + " LIMIT ?",
                (limit,),
            ).fetchall()
            sample = [dict(row) for row in sample_rows]
    except sqlite3.Error as exc:
        return {"status": "error", "error": str(exc)}

    return {
        "status": "ok",
        "source": table,
        "rowcount": rowcount,
        "schema": column_defs,
        "sample_rows": sample,
        "summary": f"{table}: {rowcount} rows, {len(column_defs)} columns",
    }


def validate_join_keys(db_path: Path, a: str, b: str) -> dict[str, Any]:
    left = parse_table_key(a)
    right = parse_table_key(b)
    if left is None or right is None:
        return {
            "status": "error",
            "error": "Arguments must be in table.column format",
        }

    resolved = Path(db_path).resolve()
    try:
        left_stats = table_key_stats(resolved, *left)
        right_stats = table_key_stats(resolved, *right)
    except sqlite3.Error as exc:
        return {"status": "error", "error": str(exc)}

    warnings: list[str] = []
    if left_stats["null_ratio"] > 0.2 or right_stats["null_ratio"] > 0.2:
        warnings.append("high_null_ratio")
    if left_stats["distinct_ratio"] < 0.1 or right_stats["distinct_ratio"] < 0.1:
        warnings.append("low_distinct_ratio")
    if left_stats["distinct_count"] > right_stats["rowcount"] * 1.2:
        warnings.append("potential_join_miss")

    passed = not warnings
    summary = "join keys look consistent" if passed else "join keys may be risky"
    return {
        "status": "ok",
        "passed": passed,
        "summary": summary,
        "warnings": warnings,
        "left": left_stats,
        "right": right_stats,
    }


__all__ = [
    "inspect_table",
    "parse_table_key",
    "table_key_stats",
    "validate_join_keys",
]
