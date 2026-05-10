"""Unit tests for brain.agent.sql_introspection."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from brain.agent.sql_introspection import (
    inspect_table,
    parse_table_key,
    table_key_stats,
    validate_join_keys,
)
from brain.state import run_migrations


def _seed_orders(db_path: Path) -> None:
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                order_id INTEGER,
                user_id INTEGER,
                created_at TEXT,
                amount REAL
            )
            """
        )
        conn.execute("DELETE FROM orders")
        conn.executemany(
            "INSERT INTO orders (order_id, user_id, created_at, amount) VALUES (?, ?, ?, ?)",
            [
                (1, 101, "2026-01-01", 42.0),
                (2, 102, "2026-01-02", 58.0),
                (3, 101, "2026-01-03", 17.5),
            ],
        )
        conn.commit()


def _seed_users(db_path: Path) -> None:
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS users (user_id INTEGER, name TEXT)")
        conn.execute("DELETE FROM users")
        conn.executemany(
            "INSERT INTO users (user_id, name) VALUES (?, ?)",
            [(101, "A"), (102, "B"), (103, "C")],
        )
        conn.commit()


def test_parse_table_key_accepts_dotted_identifier() -> None:
    assert parse_table_key("orders.user_id") == ("orders", "user_id")


def test_parse_table_key_rejects_bare_identifier() -> None:
    assert parse_table_key("orders") is None
    assert parse_table_key("") is None
    assert parse_table_key("orders.") is None


def test_inspect_table_returns_schema_and_sample(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    _seed_orders(db_path)

    result = inspect_table(db_path, "orders", sample_limit=2)
    assert result["status"] == "ok"
    assert result["rowcount"] == 3
    assert len(result["sample_rows"]) == 2
    assert {c["name"] for c in result["schema"]} >= {"order_id", "user_id"}


def test_inspect_table_rejects_invalid_identifier(tmp_path: Path) -> None:
    result = inspect_table(tmp_path / "events.db", "DROP TABLE x;")
    assert result["status"] == "error"
    assert "Invalid table name" in result["error"]


def test_inspect_table_reports_missing_table(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    result = inspect_table(db_path, "does_not_exist")
    assert result["status"] == "error"
    assert "not found" in result["error"].lower()


def test_table_key_stats_reports_distinct_and_null_ratios(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    _seed_orders(db_path)

    stats = table_key_stats(db_path, "orders", "user_id")
    assert stats["rowcount"] == 3
    assert stats["distinct_count"] == 2
    assert stats["null_count"] == 0


def test_validate_join_keys_passes_consistent_keys(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    _seed_orders(db_path)
    _seed_users(db_path)

    result = validate_join_keys(db_path, "orders.user_id", "users.user_id")
    assert result["status"] == "ok"
    assert result["passed"] is True


def test_validate_join_keys_rejects_malformed_args(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    result = validate_join_keys(db_path, "orders", "users.user_id")
    assert result["status"] == "error"
