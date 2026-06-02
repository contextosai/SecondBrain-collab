"""Tests for the ``sb sql`` CLI subcommand."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from brain.cli import sql_cmd

runner = CliRunner()


def _make_app() -> typer.Typer:
    """A fresh Typer with the ``sql`` subgroup wired under a root.

    Mirrors the production layout (``app.add_typer(sql_app, name="sql")``)
    so tests exercise the same dispatch — Typer collapses a single
    subcommand into the root, which would let ``["run", …]`` reach the
    function as a query argument. Adding the subgroup keeps the boundary
    honest.
    """
    root = typer.Typer()
    sub = typer.Typer()
    sql_cmd.register(sub)
    root.add_typer(sub, name="sql")
    return root


@pytest.fixture
def seeded_db(tmp_path: Path) -> Path:
    """An on-disk SQLite db with one tiny table, used for every test."""
    db_path = tmp_path / "demo.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("CREATE TABLE widgets (id INTEGER, label TEXT)")
        conn.executemany(
            "INSERT INTO widgets (id, label) VALUES (?, ?)",
            [(1, "alpha"), (2, "beta"), (3, "gamma")],
        )
        conn.commit()
    return db_path


# ── Happy path ────────────────────────────────────────────────────────────


def test_run_ok_renders_rows_and_exits_zero(seeded_db: Path) -> None:
    result = runner.invoke(
        _make_app(),
        ["sql", "run", "SELECT * FROM widgets ORDER BY id", "--db", str(seeded_db)],
    )
    assert result.exit_code == 0, result.stdout
    assert "alpha" in result.stdout
    assert "beta" in result.stdout
    assert "3 row(s)" in result.stdout


def test_run_json_emits_full_result_payload(seeded_db: Path) -> None:
    result = runner.invoke(
        _make_app(),
        [
            "sql",
            "run",
            "SELECT id FROM widgets WHERE id = 1",
            "--db",
            str(seeded_db),
            "--json",
        ],
    )
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["status"] == "ok"
    assert payload["columns"] == ["id"]
    assert payload["rows"] == [{"id": 1}]
    assert payload["sql_shape"] == {"select": ["id"], "where": ["id"]}


def test_run_limit_rows_truncates_table_but_keeps_count(seeded_db: Path) -> None:
    result = runner.invoke(
        _make_app(),
        [
            "sql",
            "run",
            "SELECT * FROM widgets ORDER BY id",
            "--db",
            str(seeded_db),
            "--limit-rows",
            "1",
        ],
    )
    assert result.exit_code == 0
    assert "alpha" in result.stdout
    # The second and third rows are clipped from the table render…
    assert "beta" not in result.stdout
    # …but the row count line still reflects reality.
    assert "3 row(s)" in result.stdout
    assert "+2 more rows" in result.stdout


# ── Safety contract is inherited from ExecutionGuard ──────────────────────


@pytest.mark.parametrize(
    "sql,expected_code",
    [
        ("DROP TABLE widgets", "unsafe_sql"),
        ("DELETE FROM widgets", "unsafe_sql"),
        ("SELECT 1; DROP TABLE widgets", "unsafe_sql"),
        ("PRAGMA query_only = OFF", "unsafe_sql"),
    ],
)
def test_run_rejects_unsafe_sql_with_exit_code_two(
    seeded_db: Path, sql: str, expected_code: str
) -> None:
    result = runner.invoke(
        _make_app(),
        ["sql", "run", sql, "--db", str(seeded_db), "--json"],
    )
    assert result.exit_code == 2, f"unexpected exit for {sql!r}: {result.stdout}"
    payload = json.loads(result.stdout)
    assert payload["status"] == "error"
    assert payload["error_code"] == expected_code


def test_run_empty_sql_returns_invalid_sql_with_exit_two(seeded_db: Path) -> None:
    result = runner.invoke(
        _make_app(),
        ["sql", "run", "   ", "--db", str(seeded_db), "--json"],
    )
    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["error_code"] in {"invalid_sql", "unsafe_sql"}


def test_run_table_did_not_change_after_unsafe_attempt(seeded_db: Path) -> None:
    """Defense-in-depth: even if the regex layer missed something, the table
    must still exist after a rejected ``DROP``."""
    runner.invoke(_make_app(), ["sql", "run", "DROP TABLE widgets", "--db", str(seeded_db)])
    with sqlite3.connect(str(seeded_db)) as conn:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='widgets'"
        ).fetchone()
    assert row is not None and row[0] == "widgets"


# ── Timeout path ──────────────────────────────────────────────────────────


def test_run_timeout_exits_three_with_query_timeout_code(seeded_db: Path) -> None:
    runaway = (
        "WITH RECURSIVE r(n) AS ("
        "SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 100000000"
        ") SELECT COUNT(*) FROM r"
    )
    result = runner.invoke(
        _make_app(),
        ["sql", "run", runaway, "--db", str(seeded_db), "--timeout", "0.2", "--json"],
    )
    assert result.exit_code == 3
    payload = json.loads(result.stdout)
    assert payload["status"] == "error"
    assert payload["error_code"] == "query_timeout"
    assert payload["limit_s"] == 0.2
    assert payload["elapsed_s"] >= 0.2
