"""SQL anomaly detection and recovery.

Extracted from ExecutionGuard so the anomaly / recovery logic lives
apart from execution orchestration (budget, correction memory,
introspection helpers).

Two kinds of recovery live here:

* :func:`recover_from_anomalies` is a pure rewrite driven by detected
  anomalies (zero-rows windowing, join-explosion LIMIT clamp).
* :func:`recover_from_error` uses a live connection (via
  :mod:`brain.agent.sql_connection`) to read table schemas and suggest a
  column-name correction when SQLite returns ``no such column``.
"""

from __future__ import annotations

import difflib
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import Any

from brain.agent.sql_connection import open_query_connection
from brain.kernel.sql_safety import primary_table_name

_LIMIT_PATTERN = re.compile(r"\blimit\s+\d+", re.IGNORECASE)
_NO_SUCH_COLUMN_PATTERN = re.compile(r"no such column:\s*([a-zA-Z_][a-zA-Z0-9_]*)", re.IGNORECASE)


@dataclass(frozen=True)
class GuardAnomaly:
    kind: str
    detail: dict[str, Any]


def detect_anomalies(
    sql: str,
    columns: list[str],
    rows: list[dict[str, Any]],
) -> list[GuardAnomaly]:
    anomalies: list[GuardAnomaly] = []
    rowcount = len(rows)

    if rowcount == 0:
        anomalies.append(GuardAnomaly(kind="zero_rows", detail={"rowcount": 0}))

    if " join " in sql.lower() and rowcount > 2000:
        anomalies.append(
            GuardAnomaly(kind="join_explosion", detail={"rowcount": rowcount, "threshold": 2000})
        )

    key_columns = [
        name for name in columns if any(tok in name.lower() for tok in ("id", "key", "date"))
    ]
    for column in key_columns[:5]:
        null_count = sum(1 for row in rows if row.get(column) is None)
        ratio = (null_count / rowcount) if rowcount else 0.0
        if rowcount >= 10 and ratio >= 0.6:
            anomalies.append(
                GuardAnomaly(
                    kind="null_spike",
                    detail={"column": column, "null_ratio": round(ratio, 4)},
                )
            )

    for column in columns[:12]:
        numeric_values = [
            float(row[column]) for row in rows if isinstance(row.get(column), (int, float))
        ]
        if len(numeric_values) < 10:
            continue
        med = median(numeric_values)
        if med == 0:
            continue
        max_value = max(numeric_values)
        if max_value / abs(med) >= 50:
            anomalies.append(
                GuardAnomaly(
                    kind="outlier",
                    detail={"column": column, "median": med, "max": max_value},
                )
            )

    return anomalies


def recover_from_anomalies(sql: str, anomalies: list[GuardAnomaly]) -> str | None:
    for anomaly in anomalies:
        if anomaly.kind == "join_explosion" and not _LIMIT_PATTERN.search(sql):
            return f"{sql.rstrip().rstrip(';')} LIMIT 1000"

        if anomaly.kind == "zero_rows":
            widened = re.sub(
                r"datetime\('now',\s*'-(\d+)\s*day'\)",
                lambda m: f"datetime('now', '-{max(int(m.group(1)) * 3, 30)} day')",
                sql,
                flags=re.IGNORECASE,
            )
            if widened != sql:
                return widened

    return None


def anomaly_payload(anomaly: GuardAnomaly) -> dict[str, Any]:
    return {"kind": anomaly.kind, "detail": dict(anomaly.detail)}


def extract_primary_table(sql: str) -> str | None:
    """Return the unqualified name of the outer FROM target, if any.

    Backed by :func:`brain.kernel.sql_safety.primary_table_name`: walks the
    statement's top-level tokens, skipping CTE definitions and subqueries, so
    ``WITH staff AS (SELECT * FROM emps) SELECT * FROM staff`` returns
    ``staff`` (the user-facing alias the column-recovery loop wants to
    introspect), not ``emps``.
    """
    return primary_table_name(sql)


def closest_column(value: str, options: list[str]) -> str | None:
    matches = difflib.get_close_matches(value, options, n=1, cutoff=0.65)
    return matches[0] if matches else None


def recover_from_error(sql: str, error_text: str, db_path: Path) -> str | None:
    match = _NO_SUCH_COLUMN_PATTERN.search(error_text)
    if not match:
        return None

    bad_col = match.group(1)
    table = extract_primary_table(sql)
    if not table:
        return None

    try:
        with open_query_connection(db_path, table=table) as conn:
            rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    except sqlite3.Error:
        return None

    known_columns = [str(row[1]) for row in rows if row and row[1]]
    replacement = closest_column(bad_col, known_columns)
    if not replacement:
        return None
    pattern = re.compile(rf"\b{re.escape(bad_col)}\b")
    return pattern.sub(replacement, sql)


__all__ = [
    "GuardAnomaly",
    "anomaly_payload",
    "closest_column",
    "detect_anomalies",
    "extract_primary_table",
    "recover_from_anomalies",
    "recover_from_error",
]
