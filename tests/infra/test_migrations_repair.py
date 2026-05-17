"""Schema-repair coverage for migration runner."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from brain.db.migrator import Migrator
from brain.db.topology import StateDatabase, domain_migrations_dir


def test_run_migrations_repairs_missing_memory_updated_at(temp_dir):
    """Legacy DBs missing episodic_events.updated_at are auto-repaired."""
    db_path = temp_dir / "events.db"
    migrator = Migrator(db_path)

    with sqlite3.connect(db_path) as conn:
        migrator._ensure_migrations_table(conn)  # noqa: SLF001 - test setup
        seen_versions: set[int] = set()
        for version, name, _ in migrator._get_pending_migrations():  # noqa: SLF001 - test setup
            if version in seen_versions:
                continue
            seen_versions.add(version)
            conn.execute(
                "INSERT INTO _migrations (version, name) VALUES (?, ?)",
                (version, name),
            )

        # Simulate a legacy memory schema that predates updated_at.
        conn.execute(
            """
            CREATE TABLE episodic_events (
                event_id TEXT PRIMARY KEY,
                episode_id TEXT NOT NULL,
                ts TEXT NOT NULL,
                seq_no INTEGER NOT NULL,
                event_type TEXT NOT NULL,
                actor TEXT NOT NULL,
                summary TEXT NOT NULL,
                detail_json TEXT NOT NULL DEFAULT '{}',
                entities_json TEXT NOT NULL DEFAULT '[]',
                session_id TEXT,
                trace_id TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.commit()

    applied = migrator.migrate()
    assert "repair:episodic_events.updated_at" in applied

    with sqlite3.connect(db_path) as conn:
        cols = {
            str(row[1]) for row in conn.execute("PRAGMA table_info(episodic_events)").fetchall()
        }
    assert "updated_at" in cols


def test_runtime_migrations_repair_background_session_kernel_when_ledger_is_stale(tmp_path):
    """Runtime DBs with version 10 marked applied still get the kernel schema."""
    db_path = tmp_path / "runtime.db"
    migrations_dir = domain_migrations_dir(StateDatabase.RUNTIME)
    migrator = Migrator(db_path, migrations_dir=migrations_dir)
    baseline_sql = (Path(migrations_dir) / "005_background_agent_sessions.sql").read_text(
        encoding="utf-8"
    )

    with sqlite3.connect(db_path) as conn:
        migrator._ensure_migrations_table(conn)  # noqa: SLF001 - test setup
        conn.executescript(baseline_sql)
        for version, name, _ in migrator._get_pending_migrations():  # noqa: SLF001
            conn.execute(
                "INSERT INTO _migrations (version, name) VALUES (?, ?)",
                (version, "decision_actor" if version == 10 else name),
            )
        conn.commit()

    applied = migrator.migrate()

    assert "repair:background_agent_sessions.attempt_count" in applied
    assert "repair:background_agent_artifacts" in applied
    assert "repair:_migrations.010_background_session_kernel" in applied

    with sqlite3.connect(db_path) as conn:
        session_cols = {
            str(row[1])
            for row in conn.execute("PRAGMA table_info(background_agent_sessions)").fetchall()
        }
        tables = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        migration_name = conn.execute("SELECT name FROM _migrations WHERE version = 10").fetchone()[
            0
        ]

    assert {
        "attempt_count",
        "max_retries",
        "expires_at",
        "parent_session_id",
        "branch_source_event_id",
        "branch_resume_cursor",
    }.issubset(session_cols)
    assert "background_agent_artifacts" in tables
    assert migration_name == "background_session_kernel"
