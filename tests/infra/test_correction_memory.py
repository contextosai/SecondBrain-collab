"""Unit tests for brain.agent.correction_memory."""

from __future__ import annotations

from pathlib import Path

from brain.agent.correction_memory import persist_corrections, store_correction
from brain.memory import MemoryStore
from brain.state import run_migrations


def test_store_correction_writes_memory_with_expected_metadata(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)

    assert store_correction(db_path, content="rewrote join as LIMIT 1000") is True

    rows = MemoryStore(db_path).ltm_list(category="workflow_correction", limit=10)
    assert any("rewrote join" in row.content for row in rows)
    match = next(row for row in rows if "rewrote join" in row.content)
    assert match.source_type == "workflow_guard"
    assert match.metadata.get("tags") == ["workflow", "self_correction"]


def test_store_correction_ignores_empty_content(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    assert store_correction(db_path, content="   ") is False
    assert store_correction(db_path, content="") is False


def test_persist_corrections_writes_to_sql_and_error_details(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)

    persist_corrections(
        db_path,
        [
            {"to_sql": "SELECT 1"},
            {"error": "no such column: foo"},
            {"noise": "skipped"},
        ],
    )

    rows = MemoryStore(db_path).ltm_list(category="workflow_correction", limit=10)
    contents = [row.content for row in rows]
    assert any("SELECT 1" in c for c in contents)
    assert any("no such column: foo" in c for c in contents)
    assert not any("skipped" in c for c in contents)


def test_persist_corrections_no_op_for_empty_list(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    persist_corrections(db_path, [])  # must not raise
