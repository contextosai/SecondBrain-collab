"""Unit tests for the SQL connection/attach helpers."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from brain.agent.sql_connection import (
    extract_tables,
    normalize_table_name,
    open_query_connection,
    table_to_db,
)
from brain.db.topology import StateDatabase
from brain.state import run_migrations


def test_normalize_table_name_strips_schema_and_quotes() -> None:
    assert normalize_table_name('"events"') == "events"
    assert normalize_table_name("runtime_db.events") == "events"
    assert normalize_table_name("  memory_db.memories ") == "memories"


def test_extract_tables_finds_from_and_join_targets() -> None:
    sql = "SELECT * FROM orders o JOIN users u ON o.user_id = u.id"
    assert sorted(extract_tables(sql)) == ["orders", "users"]


def test_extract_tables_handles_empty_input() -> None:
    assert extract_tables(None) == []
    assert extract_tables("") == []


def test_extract_tables_ignores_cte_aliases() -> None:
    """A CTE alias is not a real table; the previous regex tagged it as one."""
    sql = "WITH staff AS (SELECT * FROM employees) SELECT * FROM staff JOIN dept ON 1=1"
    result = sorted(extract_tables(sql))
    assert "staff" not in result
    assert "dept" in result
    assert "employees" in result


def test_extract_tables_ignores_string_literal_after_from() -> None:
    """``FROM 'from sneaky'`` is a literal value, not a table reference."""
    assert extract_tables("SELECT * FROM 'from sneaky'") == []


def test_extract_tables_walks_subqueries() -> None:
    sql = "SELECT * FROM events WHERE id IN (SELECT user_id FROM users)"
    assert sorted(extract_tables(sql)) == ["events", "users"]


def test_table_to_db_excludes_antahkarana() -> None:
    mapping = table_to_db()
    assert StateDatabase.ANTAHKARANA not in mapping.values()


def test_open_query_connection_uses_direct_file_for_unknown_tables(tmp_path: Path) -> None:
    db_path = tmp_path / "custom.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("CREATE TABLE orders (id INTEGER)")
        conn.execute("INSERT INTO orders VALUES (1)")
        conn.commit()

    with open_query_connection(db_path, sql="SELECT * FROM orders") as conn:
        row = conn.execute("SELECT COUNT(*) FROM orders").fetchone()
    assert row[0] == 1


def test_open_query_connection_attaches_domains_when_table_is_known(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)

    with open_query_connection(db_path, sql="SELECT * FROM events") as conn:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_temp_master WHERE type='view'"
            ).fetchall()
        ]
    assert "events" in tables
