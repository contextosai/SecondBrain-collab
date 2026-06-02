"""SQLite connection + multi-domain attachment for the execution guard.

Extracted from ExecutionGuard so the connection/attach dance lives apart
from execution orchestration and anomaly analysis. Callers get a context
manager that yields a :class:`sqlite3.Connection` which either:

* opens the target file directly (when the SQL references tables outside
  the known state-topology map), or
* opens an in-memory connection and ATTACHes every domain DB under
  ``state_dir`` as a schema, then creates TEMP VIEWs for known tables so
  queries can use unqualified names.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from brain.db.topology import DB_FILENAMES, TABLES_BY_DB, StateDatabase
from brain.kernel.sql_safety import extract_table_refs

_DOMAIN_SCHEMAS: dict[StateDatabase, str] = {
    StateDatabase.RUNTIME: "runtime_db",
    StateDatabase.MEMORY: "memory_db",
    StateDatabase.KNOWLEDGE: "knowledge_db",
    StateDatabase.WORK: "work_db",
    StateDatabase.TRAVEL: "travel_db",
}


def normalize_table_name(name: str) -> str:
    return str(name or "").split(".", 1)[-1].strip().strip('"')


def extract_tables(sql: str | None) -> list[str]:
    """Return unqualified table names referenced by FROM/JOIN clauses.

    Backed by :func:`brain.kernel.sql_safety.extract_table_refs`, which walks
    a :mod:`sqlparse` token tree and excludes CTE aliases and string literals
    that the previous regex used to false-match (``FROM 'from sneaky'`` no
    longer registers as a table).
    """
    if not sql:
        return []
    return [normalize_table_name(ref.qualified) for ref in extract_table_refs(sql)]


def table_to_db() -> dict[str, StateDatabase]:
    return {
        table_name: db
        for db, tables in TABLES_BY_DB.items()
        if db != StateDatabase.ANTAHKARANA
        for table_name in tables
    }


def attach_domains(conn: sqlite3.Connection, state_dir: Path) -> None:
    for db, schema_name in _DOMAIN_SCHEMAS.items():
        db_file = state_dir / DB_FILENAMES[db]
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


@contextmanager
def open_query_connection(
    db_path: Path,
    *,
    sql: str | None = None,
    table: str | None = None,
):
    resolved = Path(db_path)
    referenced_tables = extract_tables(sql)
    if table:
        referenced_tables.append(table)
    normalized = [normalize_table_name(name) for name in referenced_tables if name]

    if resolved.exists() and any(name not in table_to_db() for name in normalized):
        conn = sqlite3.connect(str(resolved))
        try:
            yield conn
        finally:
            conn.close()
        return

    state_dir = resolved.parent if resolved.suffix == ".db" else resolved
    conn = sqlite3.connect(":memory:")
    try:
        attach_domains(conn, state_dir)
        yield conn
    finally:
        conn.close()


__all__ = [
    "attach_domains",
    "extract_tables",
    "normalize_table_name",
    "open_query_connection",
    "table_to_db",
]
