from __future__ import annotations

import sqlite3
from pathlib import Path

from brain.db.migrator import Migrator
from brain.db.topology import StateDatabase, db_path_for, read_topology_meta
from brain.state import apply_split, run_migrations, split_check


def _monolith_migrations_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "brain" / "db" / "migrations"


def _runtime_migrations_dir() -> Path:
    return _monolith_migrations_dir() / "runtime"


def test_run_migrations_creates_split_domain_dbs(tmp_path) -> None:
    state_anchor = tmp_path / "events.db"
    run_migrations(state_anchor)

    runtime_db = db_path_for(StateDatabase.RUNTIME, state_anchor)
    memory_db = db_path_for(StateDatabase.MEMORY, state_anchor)
    knowledge_db = db_path_for(StateDatabase.KNOWLEDGE, state_anchor)
    work_db = db_path_for(StateDatabase.WORK, state_anchor)
    travel_db = db_path_for(StateDatabase.TRAVEL, state_anchor)
    antahkarana_db = db_path_for(StateDatabase.ANTAHKARANA, state_anchor)

    for db_path in (runtime_db, memory_db, knowledge_db, work_db, travel_db, antahkarana_db):
        assert db_path.exists()

    with sqlite3.connect(runtime_db) as conn:
        runtime_tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master").fetchall()
        }
    with sqlite3.connect(knowledge_db) as conn:
        knowledge_tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master").fetchall()
        }
    with sqlite3.connect(work_db) as conn:
        work_tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master").fetchall()}

    assert "_migrations" in runtime_tables
    assert "events" in runtime_tables
    assert "state_topology_meta" in runtime_tables
    assert "background_agent_artifacts" in runtime_tables
    assert "runtime_delegation_edges" in runtime_tables
    assert "runtime_delegation_locks" in runtime_tables
    assert "runtime_tool_contract_baselines" in runtime_tables
    assert "chat_sessions_v2" not in runtime_tables
    assert "context_compactions" not in runtime_tables
    assert "facts" not in runtime_tables

    assert "_migrations" in knowledge_tables
    assert "facts" in knowledge_tables
    assert "context_items" in knowledge_tables
    assert "events" not in knowledge_tables

    assert "_migrations" in work_tables
    assert "agent_tasks" in work_tables
    assert "task_graphs" in work_tables
    assert "travel_goals" not in work_tables


def test_run_migrations_drops_unused_session_v2_tables_from_runtime_db(tmp_path) -> None:
    state_anchor = tmp_path / "events.db"
    runtime_db = db_path_for(StateDatabase.RUNTIME, state_anchor)
    runtime_db.parent.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(runtime_db) as conn:
        conn.executescript(
            """
            CREATE TABLE _migrations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                version INTEGER NOT NULL UNIQUE,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            INSERT INTO _migrations (version, name) VALUES (1, 'baseline');

            CREATE TABLE chat_sessions (
                session_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                provider TEXT NOT NULL,
                model TEXT NOT NULL,
                web_mode TEXT NOT NULL,
                title TEXT,
                message_count INTEGER DEFAULT 0,
                updated_at TEXT
            );

            CREATE TABLE chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                tokens_estimate INTEGER,
                metadata TEXT,
                FOREIGN KEY(session_id) REFERENCES chat_sessions(session_id)
            );

            CREATE TABLE chat_sessions_v2 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT UNIQUE NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE context_compactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                compacted_at TEXT NOT NULL DEFAULT (datetime('now')),
                messages_before INTEGER NOT NULL,
                messages_after INTEGER NOT NULL,
                tokens_before INTEGER NOT NULL,
                tokens_after INTEGER NOT NULL,
                summary TEXT
            );
            """
        )
        conn.execute(
            """
            INSERT INTO chat_sessions (
                session_id, created_at, provider, model, web_mode, title, message_count, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "sess_live",
                "2026-03-28T00:00:00Z",
                "openai",
                "gpt-test",
                "auto",
                "Live session",
                1,
                "2026-03-28T00:00:00Z",
            ),
        )
        conn.execute(
            """
            INSERT INTO chat_messages (
                session_id, role, content, created_at, tokens_estimate, metadata
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                "sess_live",
                "user",
                "keep this row",
                "2026-03-28T00:00:00Z",
                3,
                "{}",
            ),
        )
        conn.execute(
            """
            INSERT INTO chat_sessions_v2 (session_id, created_at, updated_at)
            VALUES (?, ?, ?)
            """,
            ("sess_dead", "2026-03-28T00:00:00Z", "2026-03-28T00:00:00Z"),
        )
        conn.execute(
            """
            INSERT INTO context_compactions (
                session_id, compacted_at, messages_before, messages_after, tokens_before, tokens_after, summary
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,  # noqa: E501
            ("sess_dead", "2026-03-28T00:00:00Z", 4, 2, 100, 40, "dead path"),
        )
        conn.commit()

    Migrator(runtime_db, migrations_dir=_runtime_migrations_dir()).migrate()

    with sqlite3.connect(runtime_db) as conn:
        runtime_tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master").fetchall()
        }
        assert "chat_sessions_v2" not in runtime_tables
        assert "context_compactions" not in runtime_tables
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM chat_sessions WHERE session_id = 'sess_live'"
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM chat_messages WHERE session_id = 'sess_live'"
            ).fetchone()[0]
            == 1
        )
        applied_versions = {
            row[0] for row in conn.execute("SELECT version FROM _migrations").fetchall()
        }
        assert 2 in applied_versions


def test_monolith_migrator_drops_unused_session_v2_tables(tmp_path) -> None:
    legacy_db = tmp_path / "events.db"
    Migrator(legacy_db, migrations_dir=_monolith_migrations_dir()).migrate()

    with sqlite3.connect(legacy_db) as conn:
        legacy_tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master").fetchall()
        }

    assert "chat_sessions" in legacy_tables
    assert "chat_messages" in legacy_tables
    assert "chat_sessions_v2" not in legacy_tables
    assert "context_compactions" not in legacy_tables


def test_apply_split_moves_legacy_rows_and_archives_monolith(tmp_path) -> None:
    legacy_db = tmp_path / "events.db"
    Migrator(legacy_db, migrations_dir=_monolith_migrations_dir()).migrate()

    with sqlite3.connect(legacy_db) as conn:
        conn.execute(
            """
            INSERT INTO events (
                event_id, ts, event_type, actor, session_id, inputs_json, outputs_json,
                artifacts_json, status, latency_ms, trace_id, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "evt_split",
                "2026-03-26T00:00:00Z",
                "split.test",
                "tester",
                "sess_1",
                "{}",
                "{}",
                "[]",
                "completed",
                0,
                "trace_split",
                "{}",
            ),
        )
        conn.execute(
            """
            INSERT INTO long_term_memories (
                memory_id, status, category, content, content_hash, importance,
                access_count, pinned, source_type, source_episode_ids_json, entities_json,
                metadata_json, created_at, updated_at, last_accessed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "mem_split",
                "active",
                "lesson",
                "Split state migration memory entry",
                "hash_mem_split",
                0.8,
                0,
                0,
                "system_derived",
                "[]",
                "[]",
                "{}",
                "2026-03-26T00:00:00Z",
                "2026-03-26T00:00:00Z",
                None,
            ),
        )
        conn.execute(
            """
            INSERT INTO facts (
                fact_id, namespace, subject, predicate, object_text, canonical_text,
                confidence, validity_start, validity_end, last_verified_at,
                superseded_by, source_priority, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "fact_split",
                "default",
                "SecondBrain",
                "uses",
                "split state databases",
                "SecondBrain uses split state databases.",
                0.9,
                None,
                None,
                None,
                None,
                1.0,
                "{}",
            ),
        )
        conn.execute(
            """
            INSERT INTO agent_tasks (
                task_id, title, description, status, priority, labels_json, due_at,
                parent_id, blockers_json, source, metadata_json, created_at, updated_at,
                owner, owner_person_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "task_split",
                "Split the state DB",
                "Move work tables into work.db",
                "open",
                "high",
                "[]",
                None,
                None,
                "[]",
                "agent",
                "{}",
                "2026-03-26T00:00:00Z",
                "2026-03-26T00:00:00Z",
                "platform",
                None,
            ),
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS governed_actions (
                action_id TEXT PRIMARY KEY,
                action_type TEXT NOT NULL,
                title TEXT NOT NULL,
                target TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'drafted',
                requires_approval INTEGER NOT NULL DEFAULT 0,
                approval_gate TEXT,
                approval_status TEXT NOT NULL DEFAULT 'not_required',
                policy_level TEXT NOT NULL DEFAULT 'advisor',
                trace_id TEXT NOT NULL DEFAULT '',
                source_type TEXT NOT NULL DEFAULT '',
                source_ref TEXT NOT NULL DEFAULT '',
                result_ref TEXT,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                executed_at TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO governed_actions (
                action_id, action_type, title, target, status, requires_approval,
                approval_gate, approval_status, policy_level, trace_id, source_type,
                source_ref, result_ref, metadata_json, created_at, updated_at, executed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "act_split",
                "draft_send",
                "Send split-state note",
                "alex@example.com",
                "pending_approval",
                1,
                "human_review",
                "pending",
                "advisor",
                "trace_split_action",
                "draft_send_request",
                "draft_split",
                None,
                "{}",
                "2026-03-26T00:00:00Z",
                "2026-03-26T00:00:00Z",
                None,
            ),
        )
        conn.execute(
            """
            INSERT INTO travel_goals (
                goal_id, user_id, goal_type, status, destination, origin,
                date_start, date_end, budget_amount, budget_currency, preferences_json,
                risk_profile_json, constraints_json, metadata_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "goal_split",
                "default",
                "trip",
                "planning",
                "Goa",
                "DEL",
                "2026-12-20",
                "2026-12-25",
                50000.0,
                "INR",
                "{}",
                "{}",
                "{}",
                "{}",
                "2026-03-26T00:00:00Z",
                "2026-03-26T00:00:00Z",
            ),
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS karma_next_actions (
                id TEXT PRIMARY KEY,
                karma_id TEXT NOT NULL,
                description TEXT NOT NULL,
                status TEXT DEFAULT 'pending',
                due_date TEXT,
                goal_id TEXT,
                source TEXT DEFAULT 'reflection',
                created_at TEXT DEFAULT (datetime('now')),
                completed_at TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO karma_next_actions (
                id, karma_id, description, status, due_date, goal_id, source, created_at, completed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,  # noqa: E501
            (
                "karma_action_1",
                "karma_1",
                "Follow up on the split rollout",
                "pending",
                None,
                None,
                "reflection",
                "2026-03-26T00:00:00Z",
                None,
            ),
        )
        conn.commit()

    status_before = split_check(tmp_path)
    assert status_before.split_required is True
    assert status_before.split_applied is False

    result = apply_split(tmp_path)
    archive_path = Path(result["legacy_archive_path"])

    assert not legacy_db.exists()
    assert archive_path.exists()

    runtime_db = db_path_for(StateDatabase.RUNTIME, tmp_path)
    memory_db = db_path_for(StateDatabase.MEMORY, tmp_path)
    knowledge_db = db_path_for(StateDatabase.KNOWLEDGE, tmp_path)
    work_db = db_path_for(StateDatabase.WORK, tmp_path)
    travel_db = db_path_for(StateDatabase.TRAVEL, tmp_path)
    antahkarana_db = db_path_for(StateDatabase.ANTAHKARANA, tmp_path)

    with sqlite3.connect(runtime_db) as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM events WHERE event_id = 'evt_split'").fetchone()[0]
            == 1
        )
    with sqlite3.connect(memory_db) as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM long_term_memories WHERE memory_id = 'mem_split'"
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute("SELECT COUNT(*) FROM ltm_fts WHERE ltm_fts MATCH 'migration'").fetchone()[
                0
            ]
            >= 1
        )
    with sqlite3.connect(knowledge_db) as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM facts WHERE fact_id = 'fact_split'").fetchone()[0]
            == 1
        )
    with sqlite3.connect(work_db) as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM agent_tasks WHERE task_id = 'task_split'"
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM governed_actions WHERE action_id = 'act_split'"
            ).fetchone()[0]
            == 1
        )
    with sqlite3.connect(travel_db) as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM travel_goals WHERE goal_id = 'goal_split'"
            ).fetchone()[0]
            == 1
        )
    with sqlite3.connect(antahkarana_db) as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM karma_next_actions WHERE id = 'karma_action_1'"
            ).fetchone()[0]
            == 1
        )

    meta = read_topology_meta(runtime_db)
    assert meta["topology_version"] == 2
    assert meta["split_migration"]["applied"] is True
    assert meta["split_migration"]["table_counts"]["events"]["source"] == 1
    assert meta["split_migration"]["table_counts"]["facts"]["source"] == 1
    assert meta["split_migration"]["table_counts"]["governed_actions"]["source"] == 1

    status_after = split_check(tmp_path)
    assert status_after.split_required is False
    assert status_after.split_applied is True
