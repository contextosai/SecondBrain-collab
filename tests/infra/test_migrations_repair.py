"""Schema-repair coverage for migration runner."""

from __future__ import annotations

import sqlite3

from brain.db.migrator import Migrator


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
