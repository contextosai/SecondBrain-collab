"""Unit tests for SQL anomaly detection and recovery."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from brain.agent.sql_anomaly import (
    GuardAnomaly,
    anomaly_payload,
    closest_column,
    detect_anomalies,
    extract_primary_table,
    recover_from_anomalies,
    recover_from_error,
)
from brain.state import run_migrations


def test_detect_anomalies_flags_zero_rows() -> None:
    anomalies = detect_anomalies("SELECT * FROM orders", ["order_id"], [])
    assert [a.kind for a in anomalies] == ["zero_rows"]


def test_detect_anomalies_flags_join_explosion() -> None:
    rows = [{"x": 1} for _ in range(2100)]
    anomalies = detect_anomalies("SELECT * FROM a JOIN b ON a.id = b.id", ["x"], rows)
    kinds = {a.kind for a in anomalies}
    assert "join_explosion" in kinds


def test_detect_anomalies_flags_null_spike_on_id_columns() -> None:
    rows = [{"user_id": None if i < 8 else i} for i in range(10)]
    anomalies = detect_anomalies("SELECT * FROM t", ["user_id"], rows)
    assert any(a.kind == "null_spike" for a in anomalies)


def test_detect_anomalies_flags_outlier() -> None:
    rows = [{"amount": 1.0} for _ in range(10)]
    rows.append({"amount": 500.0})
    anomalies = detect_anomalies("SELECT amount FROM t", ["amount"], rows)
    assert any(a.kind == "outlier" for a in anomalies)


def test_recover_from_anomalies_widens_zero_rows_window() -> None:
    sql = "SELECT * FROM orders WHERE created_at >= datetime('now', '-1 day')"
    rewritten = recover_from_anomalies(
        sql, [GuardAnomaly(kind="zero_rows", detail={"rowcount": 0})]
    )
    assert rewritten is not None
    assert "-30 day" in rewritten


def test_recover_from_anomalies_adds_limit_for_join_explosion() -> None:
    sql = "SELECT * FROM a JOIN b ON a.id = b.id"
    rewritten = recover_from_anomalies(
        sql, [GuardAnomaly(kind="join_explosion", detail={"rowcount": 9000})]
    )
    assert rewritten is not None
    assert "LIMIT 1000" in rewritten


def test_recover_from_anomalies_skips_when_limit_present() -> None:
    sql = "SELECT * FROM a JOIN b ON a.id = b.id LIMIT 10"
    rewritten = recover_from_anomalies(
        sql, [GuardAnomaly(kind="join_explosion", detail={"rowcount": 9000})]
    )
    assert rewritten is None


def test_anomaly_payload_roundtrip() -> None:
    anomaly = GuardAnomaly(kind="zero_rows", detail={"rowcount": 0})
    payload = anomaly_payload(anomaly)
    assert payload == {"kind": "zero_rows", "detail": {"rowcount": 0}}


def test_extract_primary_table_finds_first_from_target() -> None:
    assert extract_primary_table("SELECT * FROM orders WHERE id = 1") == "orders"


def test_extract_primary_table_returns_none_without_from() -> None:
    assert extract_primary_table("DROP TABLE orders") is None


def test_extract_primary_table_prefers_outer_from_over_cte_body() -> None:
    """A CTE alias is what the user references; ``emps`` is hidden internal state.

    The previous regex matched the first ``from`` anywhere in the string,
    which made column-recovery introspect the wrong table.
    """
    sql = "WITH staff AS (SELECT * FROM emps) SELECT * FROM staff WHERE x = 1"
    assert extract_primary_table(sql) == "staff"


def test_extract_primary_table_ignores_subquery_in_where() -> None:
    sql = "SELECT * FROM orders WHERE user_id IN (SELECT id FROM users)"
    assert extract_primary_table(sql) == "orders"


def test_extract_primary_table_strips_schema_qualifier() -> None:
    """``PRAGMA table_info(name)`` does not accept ``db.table``; the
    qualifier must be dropped so the recovery loop's introspection works."""
    assert extract_primary_table("SELECT * FROM runtime_db.events") == "events"


def test_extract_primary_table_ignores_string_literal_from() -> None:
    assert extract_primary_table("SELECT * FROM 'from sneaky'") is None


def test_closest_column_returns_best_match() -> None:
    assert closest_column("usre_id", ["user_id", "order_id", "amount"]) == "user_id"


def test_closest_column_returns_none_when_no_candidate_is_close() -> None:
    assert closest_column("zzz", ["user_id", "order_id"]) is None


def test_recover_from_error_rewrites_misspelled_column(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS orders (order_id INTEGER, user_id INTEGER)")
        conn.commit()

    rewritten = recover_from_error(
        "SELECT usre_id FROM orders",
        "no such column: usre_id",
        db_path,
    )
    assert rewritten == "SELECT user_id FROM orders"


def test_recover_from_error_returns_none_for_other_errors(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    assert recover_from_error("SELECT * FROM orders", "syntax error", db_path) is None
