"""Shared DuckDB query execution helpers for local analytics tools."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from brain.db.topology import DB_FILENAMES, LEGACY_EVENTS_DB, TABLE_TO_DB, resolve_db_path


def execute_duckdb_query(arguments: dict[str, Any]) -> dict[str, Any]:
    sql = str(arguments.get("sql", "")).strip()
    if not sql:
        return {"error": "sql is required"}
    try:
        import duckdb  # type: ignore[import-not-found]
    except Exception as exc:
        return {"error": f"duckdb is required for duckdb_query: {exc}"}

    conn = duckdb.connect(":memory:")
    try:
        sources = arguments.get("sources") or {}
        if not isinstance(sources, dict):
            return {"error": "sources must be an object"}
        for table_name, uri in sources.items():
            register_source(conn, str(table_name), str(uri))

        result = conn.execute(sql)
        columns = [item[0] for item in (result.description or [])]
        rows = result.fetchall()
        row_limit = int(arguments.get("row_limit") or 100)
        limited_rows = [list(row) for row in rows[:row_limit]]
        return {
            "columns": columns,
            "rows": limited_rows,
            "row_count": len(rows),
            "chart": suggest_chart(columns, limited_rows),
        }
    finally:
        conn.close()


def register_source(conn: Any, table_name: str, uri: str) -> None:
    if uri.startswith("csv:"):
        path = uri[4:]
        conn.execute(
            f"CREATE OR REPLACE VIEW {table_name} AS SELECT * FROM read_csv_auto(?)", [path]
        )
        return
    if uri.startswith("parquet:"):
        path = uri[8:]
        conn.execute(
            f"CREATE OR REPLACE VIEW {table_name} AS SELECT * FROM read_parquet(?)", [path]
        )
        return
    if uri.startswith("sqlite:"):
        payload = uri[7:]
        if "#" not in payload:
            raise ValueError("sqlite sources must use sqlite:/path.db#table")
        db_path, source_table = payload.split("#", 1)
        register_sqlite_table(conn, table_name, db_path, source_table)
        return
    raise ValueError(f"Unsupported analytics source: {uri}")


def register_sqlite_table(conn: Any, table_name: str, db_path: str, source_table: str) -> None:
    resolved_db_path = db_path
    if source_table in TABLE_TO_DB:
        candidate = Path(db_path).expanduser()
        expected_name = DB_FILENAMES[TABLE_TO_DB[source_table]]
        if candidate.suffix != ".db" or candidate.name in {expected_name, LEGACY_EVENTS_DB}:
            resolved_db_path = resolve_db_path(candidate, TABLE_TO_DB[source_table])
    with sqlite3.connect(str(resolved_db_path)) as sqlite_conn:
        cursor = sqlite_conn.execute(f"SELECT * FROM {source_table}")
        columns = [item[0] for item in cursor.description or []]
        rows = cursor.fetchall()
    column_sql = ", ".join(f'"{column}" VARCHAR' for column in columns) or '"value" VARCHAR'
    conn.execute(f'CREATE OR REPLACE TABLE "{table_name}" ({column_sql})')
    if not rows:
        return
    placeholders = ", ".join("?" for _ in columns)
    conn.executemany(f'INSERT INTO "{table_name}" VALUES ({placeholders})', rows)


def suggest_chart(columns: list[str], rows: list[list[Any]]) -> dict[str, Any]:
    if len(columns) < 2 or not rows:
        return {"type": "table"}
    first = rows[0]
    numeric_cols = [
        idx
        for idx, value in enumerate(first[1:], start=1)
        if isinstance(value, (int, float)) and not isinstance(value, bool)
    ]
    if not numeric_cols:
        return {"type": "table"}
    chart_type = "line" if len(rows) > 3 else "bar"
    return {
        "type": chart_type,
        "x": columns[0],
        "y": [columns[idx] for idx in numeric_cols],
    }


__all__ = ["execute_duckdb_query", "register_source", "register_sqlite_table", "suggest_chart"]
