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
