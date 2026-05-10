"""Load a dataset into a SQLite database table for SQL-based analysis."""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from brain.datasets.loader import load_dataset


def load_into_sqlite(
    rows: list[dict[str, Any]],
    table_name: str,
    db_path: Path | None = None,
) -> Path:
    """Load rows into a SQLite table and return the database path.

    If db_path is None, a temporary file is created (caller owns cleanup).

    Args:
        rows: List of dicts (uniform keys expected).
        table_name: SQLite table name to create/replace.
        db_path: Path for the SQLite database (created if absent).

    Returns:
        Path to the SQLite database file.
    """
    if db_path is None:
        tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        tmp.close()
        db_path = Path(tmp.name)
    else:
        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)

    if not rows:
        # Create empty DB
        con = sqlite3.connect(db_path)
        con.close()
        return db_path

    headers = list(rows[0].keys())
    col_defs = _infer_column_defs(headers, rows)

    con = sqlite3.connect(db_path)
    try:
        cols_sql = ", ".join(f'"{c}" {t}' for c, t in col_defs)
        con.execute(f'DROP TABLE IF EXISTS "{table_name}"')
        con.execute(f'CREATE TABLE "{table_name}" ({cols_sql})')

        placeholders = ", ".join("?" for _ in headers)
        con.executemany(
            f'INSERT INTO "{table_name}" VALUES ({placeholders})',
            [tuple(row.get(h) for h in headers) for row in rows],
        )
        con.commit()
    finally:
        con.close()

    return db_path


def load_file_into_sqlite(
    file_path: str | Path,
    table_name: str | None = None,
    db_path: Path | None = None,
) -> tuple[Path, str]:
    """Load a dataset file into SQLite and return (db_path, table_name).

    Args:
        file_path: Source file (CSV, TSV, Excel, JSON, JSONL).
        table_name: Table name to use; defaults to stem of file_path.
        db_path: Target SQLite path; defaults to a temp file.

    Returns:
        (db_path, table_name) tuple.
    """
    fp = Path(file_path)
    if table_name is None:
        # Sanitise stem as a valid identifier
        table_name = _sanitise_name(fp.stem)

    rows, _ = load_dataset(fp)
    result_db = load_into_sqlite(rows, table_name, db_path=db_path)
    return result_db, table_name


def _infer_column_defs(
    headers: list[str],
    rows: list[dict[str, Any]],
    sample_size: int = 50,
) -> list[tuple[str, str]]:
    """Infer SQLite affinity types from a sample of rows."""
    sample = rows[:sample_size]
    col_defs = []
    for h in headers:
        vals = [row.get(h) for row in sample if row.get(h) is not None and row.get(h) != ""]
        col_defs.append((h, _col_type(vals)))
    return col_defs


def _col_type(values: list[Any]) -> str:
    if not values:
        return "TEXT"
    int_ok = float_ok = True
    for v in values:
        s = str(v).strip()
        try:
            int(s)
        except (ValueError, TypeError):
            int_ok = False
        try:
            float(s)
        except (ValueError, TypeError):
            float_ok = False
    if int_ok:
        return "INTEGER"
    if float_ok:
        return "REAL"
    return "TEXT"


def _sanitise_name(name: str) -> str:
    """Turn a filename stem into a valid SQLite table identifier."""
    import re

    safe = re.sub(r"[^a-zA-Z0-9_]", "_", name)
    if safe and safe[0].isdigit():
        safe = "t_" + safe
    return safe or "data"
