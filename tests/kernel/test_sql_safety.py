"""Tests for the kernel SQL safety primitive."""

from __future__ import annotations

import pytest

import sqlite3
import time

from brain.kernel.sql_safety import (
    QueryTimedOut,
    SqlShape,
    SqlVerdict,
    extract_sql_shape,
    extract_table_refs,
    inspect_sql,
    is_read_only_sql,
    primary_table_name,
    query_deadline,
)


# ── Read-only verdict ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "SELECT * FROM orders",
        "SELECT * FROM orders o JOIN users u ON o.user_id = u.id",
        "WITH x AS (SELECT 1) SELECT * FROM x",
        "EXPLAIN SELECT * FROM x",
        "PRAGMA table_info(events)",
        "PRAGMA database_list",
        "SELECT 1 UNION SELECT 2",
        "VALUES (1, 2), (3, 4)",
        "select * from runtime_db.events",
    ],
)
def test_inspect_sql_accepts_read_only(sql: str) -> None:
    verdict = is_read_only_sql(sql)
    assert verdict.safe, f"expected safe, got {verdict!r}"
    assert verdict.ok and verdict.verifiable


@pytest.mark.parametrize(
    "sql,kind",
    [
        ("", "empty"),
        ("   ", "empty"),
        ("INSERT INTO foo VALUES (1)", "INSERT"),
        ("UPDATE x SET y = 1", "UPDATE"),
        ("DELETE FROM x", "DELETE"),
        ("CREATE TABLE x (id INT)", "DDL"),
        ("DROP TABLE x", "DDL"),
        ("ALTER TABLE x RENAME TO y", "DDL"),
        ("VACUUM", "VACUUM"),
        ("ATTACH DATABASE 'foo.db' AS bar", "ATTACH"),
        ("DETACH DATABASE bar", "DETACH"),
        ("REINDEX", "REINDEX"),
        ("PRAGMA query_only = ON", "pragma-setter"),
        ("PRAGMA foreign_keys = OFF", "pragma-setter"),
    ],
)
def test_inspect_sql_rejects_unsafe(sql: str, kind: str) -> None:
    verdict = is_read_only_sql(sql)
    assert not verdict.safe, f"expected unsafe for {kind!r}, got {verdict!r}"
    assert verdict.verifiable, "rejection should be verifiable, not undecided"
    assert verdict.reason


def test_inspect_sql_rejects_multi_statement_by_default() -> None:
    verdict = is_read_only_sql("SELECT 1; SELECT 2")
    assert not verdict.safe
    assert verdict.statement_count == 2
    assert "multi-statement" in verdict.reason


def test_inspect_sql_rejects_select_followed_by_drop() -> None:
    """The classic injection vector — first statement looks innocent."""
    verdict = is_read_only_sql("SELECT 1; DROP TABLE orders;")
    assert not verdict.safe
    assert verdict.statement_count == 2


def test_inspect_sql_allow_multi_opt_in() -> None:
    verdict = is_read_only_sql("SELECT 1; SELECT 2", allow_multi=True)
    assert verdict.safe
    assert verdict.statement_count == 2


def test_inspect_sql_allow_multi_still_rejects_writes() -> None:
    """Opting in to multi-statement must not weaken the read-only check."""
    verdict = is_read_only_sql("SELECT 1; DROP TABLE x", allow_multi=True)
    assert not verdict.safe
    assert "DROP" in verdict.reason


def test_verdict_default_fails_closed() -> None:
    """A caller that forgets to check ``verifiable`` still gets a safe default."""
    v = SqlVerdict(ok=False, verifiable=False)
    assert not v.safe


# ── Table extraction ──────────────────────────────────────────────────────


def test_extract_table_refs_simple_from() -> None:
    refs = extract_table_refs("SELECT * FROM orders")
    assert [r.qualified for r in refs] == ["orders"]


def test_extract_table_refs_from_and_joins() -> None:
    sql = "SELECT * FROM orders o JOIN users u ON o.user_id = u.id"
    refs = extract_table_refs(sql)
    assert sorted(r.qualified for r in refs) == ["orders", "users"]


def test_extract_table_refs_excludes_cte_alias() -> None:
    sql = "WITH x AS (SELECT * FROM orders) SELECT * FROM x JOIN users ON 1=1"
    refs = [r.qualified for r in extract_table_refs(sql)]
    assert "x" not in refs
    assert "orders" in refs  # underlying table picked up
    assert "users" in refs


def test_extract_table_refs_multiple_ctes() -> None:
    sql = (
        "WITH x AS (SELECT * FROM orders), y AS (SELECT * FROM users) SELECT * FROM x JOIN y ON 1=1"
    )
    refs = sorted(r.qualified for r in extract_table_refs(sql))
    assert refs == ["orders", "users"]


def test_extract_table_refs_handles_string_literal_after_from() -> None:
    """The previous regex matched ``FROM 'from sneaky'`` as a table."""
    assert extract_table_refs("SELECT * FROM 'from sneaky'") == []


def test_extract_table_refs_preserves_schema_qualifier() -> None:
    refs = extract_table_refs("SELECT * FROM runtime_db.events")
    assert len(refs) == 1
    assert refs[0].schema == "runtime_db"
    assert refs[0].name == "events"
    assert refs[0].qualified == "runtime_db.events"


def test_extract_table_refs_walks_subquery_in_where() -> None:
    sql = "SELECT * FROM events WHERE id IN (SELECT user_id FROM users)"
    refs = sorted(r.qualified for r in extract_table_refs(sql))
    assert refs == ["events", "users"]


def test_extract_table_refs_handles_quoted_identifier() -> None:
    refs = extract_table_refs('SELECT * FROM "events"')
    assert [r.name for r in refs] == ["events"]


def test_extract_table_refs_empty_on_parse_failure() -> None:
    """Empty/whitespace input returns empty, no exception."""
    assert extract_table_refs("") == []
    assert extract_table_refs("   ") == []


# ── Combined inspection ───────────────────────────────────────────────────


def test_inspect_sql_returns_tables_and_ctes_together() -> None:
    inspection = inspect_sql(
        "WITH staff AS (SELECT * FROM employees) SELECT * FROM staff JOIN dept ON 1=1"
    )
    assert inspection.verdict.safe
    assert "staff" in inspection.cte_names
    table_names = {t.name for t in inspection.tables}
    assert "employees" in table_names
    assert "dept" in table_names
    assert "staff" not in table_names


# ── Outer-table / primary-table semantics ─────────────────────────────────


def test_primary_table_name_returns_outer_alias_not_cte_body() -> None:
    sql = "WITH staff AS (SELECT * FROM emps) SELECT * FROM staff WHERE x = 1"
    assert primary_table_name(sql) == "staff"


def test_primary_table_name_returns_outer_table_with_subquery_in_where() -> None:
    sql = "SELECT * FROM orders WHERE user_id IN (SELECT id FROM users)"
    assert primary_table_name(sql) == "orders"


def test_primary_table_name_strips_schema_qualifier() -> None:
    assert primary_table_name("SELECT * FROM runtime_db.events") == "events"


def test_primary_table_name_none_for_unsafe_or_no_from() -> None:
    assert primary_table_name("SELECT 1") is None
    assert primary_table_name("DROP TABLE x") is None
    assert primary_table_name("") is None


def test_inspection_outer_tables_isolated_from_cte_body() -> None:
    inspection = inspect_sql(
        "WITH staff AS (SELECT * FROM emps) SELECT * FROM staff JOIN dept ON 1=1"
    )
    outer = {t.name for t in inspection.outer_tables}
    assert outer == {"staff", "dept"}
    all_tables = {t.name for t in inspection.tables}
    assert "emps" in all_tables  # picked up by full walker


# ── Per-clause column shape ───────────────────────────────────────────────


def test_sql_shape_empty_for_select_star() -> None:
    shape = extract_sql_shape("SELECT * FROM orders")
    assert shape.is_empty
    assert shape.to_dict() == {}


def test_sql_shape_select_and_where() -> None:
    shape = extract_sql_shape("SELECT user_id, amount FROM orders WHERE status = 'paid'")
    assert shape.select == ("user_id", "amount")
    assert shape.where == ("status",)


def test_sql_shape_strips_table_alias_and_function_name() -> None:
    sql = (
        "SELECT u.name, o.amount, COUNT(*) FROM users u JOIN orders o "
        "ON u.id = o.user_id WHERE o.created_at > '2025-01-01' "
        "GROUP BY u.name HAVING SUM(o.amount) > 100 ORDER BY u.name DESC"
    )
    shape = extract_sql_shape(sql)
    assert shape.select == ("name", "amount")  # u./o. dropped, COUNT(*) yields nothing
    assert shape.where == ("created_at",)
    assert shape.join_on == ("id", "user_id")
    assert shape.group_by == ("name",)
    assert shape.having == ("amount",)
    assert shape.order_by == ("name",)


def test_sql_shape_to_dict_omits_empty_clauses() -> None:
    shape = extract_sql_shape("SELECT user_id FROM orders")
    assert shape.to_dict() == {"select": ["user_id"]}


def test_sql_shape_ignores_cte_body() -> None:
    """``WITH ... AS (SELECT ... WHERE x)`` must not leak into outer WHERE."""
    sql = (
        "WITH recent AS (SELECT * FROM orders WHERE created_at > '2025-01-01') "
        "SELECT user_id FROM recent"
    )
    shape = extract_sql_shape(sql)
    assert shape.where == ()  # outer query has no WHERE
    assert shape.select == ("user_id",)


def test_sql_shape_empty_on_unparseable() -> None:
    assert extract_sql_shape("").is_empty
    assert extract_sql_shape("   ").is_empty


def test_sql_shape_dataclass_default() -> None:
    """SqlShape() with no args is empty — used as the placeholder default."""
    assert SqlShape().is_empty
    assert SqlShape().to_dict() == {}


# ── Query deadline ────────────────────────────────────────────────────────


def test_query_deadline_aborts_runaway_recursive_cte() -> None:
    """A recursive CTE that would spin must be cancelled within the budget."""
    conn = sqlite3.connect(":memory:")
    sql = """
        WITH RECURSIVE r(n) AS (
            SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 100000000
        )
        SELECT COUNT(*) FROM r
    """
    start = time.monotonic()
    with pytest.raises(QueryTimedOut) as info:
        with query_deadline(conn, 0.2):
            conn.execute(sql).fetchone()
    elapsed = time.monotonic() - start

    assert elapsed < 0.5, f"deadline did not interrupt within budget: {elapsed:.3f}s"
    assert info.value.elapsed_s >= 0.2
    assert info.value.limit_s == 0.2


def test_query_deadline_allows_fast_query_to_complete() -> None:
    conn = sqlite3.connect(":memory:")
    with query_deadline(conn, 5.0):
        row = conn.execute("SELECT 42").fetchone()
    assert row == (42,)


def test_query_deadline_clears_progress_handler_on_success() -> None:
    """A second query outside the context must not be aborted by a stale handler."""
    conn = sqlite3.connect(":memory:")
    with query_deadline(conn, 0.001, check_every=1):
        # Inside the context, a tiny deadline can fire even on `SELECT 1`.
        try:
            conn.execute("SELECT 1").fetchone()
        except QueryTimedOut:
            pass

    # Outside the context the handler must be removed; a real query runs cleanly.
    assert conn.execute("SELECT 99").fetchone() == (99,)


def test_query_deadline_clears_progress_handler_on_exception() -> None:
    conn = sqlite3.connect(":memory:")
    sql = "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM r WHERE n<10000000) SELECT * FROM r"
    with pytest.raises(QueryTimedOut):
        with query_deadline(conn, 0.05):
            conn.execute(sql).fetchall()

    # Handler cleared — a normal query still runs.
    assert conn.execute("SELECT 7").fetchone() == (7,)


def test_query_deadline_rejects_non_positive_timeout() -> None:
    conn = sqlite3.connect(":memory:")
    with pytest.raises(ValueError):
        with query_deadline(conn, 0):
            pass
    with pytest.raises(ValueError):
        with query_deadline(conn, -1.0):
            pass


def test_query_deadline_preserves_unrelated_operational_error() -> None:
    """An OperationalError before the deadline must not be reclassified."""
    conn = sqlite3.connect(":memory:")
    with pytest.raises(sqlite3.OperationalError) as info:
        with query_deadline(conn, 5.0):
            conn.execute("SELECT * FROM missing_table")
    assert not isinstance(info.value, QueryTimedOut)
    assert "no such table" in str(info.value).lower()
