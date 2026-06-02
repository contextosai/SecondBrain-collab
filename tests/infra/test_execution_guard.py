"""Execution guard anomaly detection and recovery tests."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from brain.agent.execution_guard import ExecutionGuard
from brain.config import Settings
from brain.state import run_migrations


def _seed(db_path: Path) -> None:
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
        conn.execute(
            """
            INSERT INTO orders (order_id, user_id, created_at, amount)
            VALUES (1, 101, datetime('now', '-10 day'), 42.0)
            """
        )
        conn.commit()


def test_execution_guard_recovers_zero_rows_with_wider_window(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    _seed(db_path)

    guard = ExecutionGuard(db_path=db_path, settings=Settings())
    result = guard.execute_query(
        sql="SELECT * FROM orders WHERE created_at >= datetime('now', '-1 day')",
        db_path=db_path,
        detect_and_recover=True,
    )

    assert result["status"] == "ok"
    assert result["rows"]
    assert result["corrections"]


def test_execution_guard_recovers_missing_column_name(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    _seed(db_path)

    guard = ExecutionGuard(db_path=db_path, settings=Settings())
    result = guard.execute_query(
        sql="SELECT usre_id FROM orders",
        db_path=db_path,
        detect_and_recover=True,
    )

    assert result["status"] == "ok"
    assert "user_id" in result["columns"]


def test_execution_guard_rejects_unsafe_sql_before_execute(tmp_path: Path) -> None:
    """DDL and DML must be rejected pre-flight, not surfaced as sqlite errors."""
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    _seed(db_path)

    guard = ExecutionGuard(db_path=db_path, settings=Settings())

    for sql in [
        "DROP TABLE orders",
        "DELETE FROM orders",
        "INSERT INTO orders (order_id) VALUES (99)",
        "ATTACH DATABASE 'evil.db' AS bad",
        "PRAGMA query_only = OFF",
    ]:
        result = guard.execute_query(sql=sql, db_path=db_path, detect_and_recover=True)
        assert result["status"] == "error", f"{sql!r} unexpectedly executed: {result!r}"
        assert result["error_code"] == "unsafe_sql"
        assert "rejected" in result["error"].lower()


def test_execution_guard_returns_timeout_for_runaway_query(tmp_path: Path) -> None:
    """A query that would spin past the deadline must surface query_timeout,
    not loop the anomaly-recovery rewriter trying to fix a structurally
    valid but expensive query."""
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    _seed(db_path)

    guard = ExecutionGuard(db_path=db_path, settings=Settings())
    runaway = (
        "WITH RECURSIVE r(n) AS ("
        "SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 100000000"
        ") SELECT COUNT(*) FROM r"
    )
    result = guard.execute_query(
        sql=runaway,
        db_path=db_path,
        detect_and_recover=True,
        timeout_s=0.2,
    )

    assert result["status"] == "error"
    assert result["error_code"] == "query_timeout"
    assert result["limit_s"] == 0.2
    assert result["elapsed_s"] >= 0.2
    # The 3-attempt recovery loop must not have rewritten an expensive query —
    # timeouts are not anomalies to be auto-fixed.
    assert result["corrections"] == []


def test_execution_guard_attaches_sql_shape_to_successful_result(tmp_path: Path) -> None:
    """Successful queries surface their per-clause column shape for transparency."""
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    _seed(db_path)

    guard = ExecutionGuard(db_path=db_path, settings=Settings())
    result = guard.execute_query(
        sql="SELECT user_id FROM orders WHERE user_id = 101 ORDER BY created_at DESC",
        db_path=db_path,
        detect_and_recover=False,
    )

    assert result["status"] == "ok"
    shape = result.get("sql_shape")
    assert shape == {
        "select": ["user_id"],
        "where": ["user_id"],
        "order_by": ["created_at"],
    }


def test_execution_guard_rejects_multi_statement_injection(tmp_path: Path) -> None:
    """A trailing DROP after a SELECT must not be executed even though
    SQLite's ``query_only`` PRAGMA would silently ignore the second statement."""
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    _seed(db_path)

    guard = ExecutionGuard(db_path=db_path, settings=Settings())
    result = guard.execute_query(
        sql="SELECT * FROM orders; DROP TABLE orders;",
        db_path=db_path,
        detect_and_recover=True,
    )

    assert result["status"] == "error"
    assert result["error_code"] == "unsafe_sql"

    # The table must still exist after the rejection.
    with sqlite3.connect(str(db_path)) as conn:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='orders'"
        ).fetchone()
    assert row is not None and row[0] == "orders"
