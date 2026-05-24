"""Canonical state database topology and split-migration helpers."""

from __future__ import annotations

import json
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any


class StateDatabase(str, Enum):
    RUNTIME = "runtime"
    MEMORY = "memory"
    KNOWLEDGE = "knowledge"
    WORK = "work"
    TRAVEL = "travel"
    ANTAHKARANA = "antahkarana"


TOPOLOGY_VERSION = 2
LEGACY_EVENTS_DB = "events.db"

DB_FILENAMES: dict[StateDatabase, str] = {
    StateDatabase.RUNTIME: "runtime.db",
    StateDatabase.MEMORY: "memory.db",
    StateDatabase.KNOWLEDGE: "knowledge.db",
    StateDatabase.WORK: "work.db",
    StateDatabase.TRAVEL: "travel.db",
    StateDatabase.ANTAHKARANA: "antahkarana.db",
}

RUNTIME_TABLES = [
    "a2a_agent_cards",
    "a2a_dlq",
    "a2a_messages",
    "a2a_task_events",
    "actions",
    "answers",
    "background_agent_checkpoints",
    "background_agent_artifacts",
    "background_agent_sessions",
    "approval_records",
    "approval_requests",
    "approval_decision_ledger",
    "approvals",
    "chat_messages",
    "chat_sessions",
    "command_approvals",
    "context_provenance_records",
    "decision_records",
    "decision_traces",
    "events",
    "file_hashes",
    "gateway_inbound_dedupe",
    "gateway_outbound_queue",
    "identities",
    "ingests",
    "integration_runs",
    "integrations",
    "mcp_approval_memory",
    "mcp_eval_results",
    "mcp_eval_runs",
    "mcp_governance_overrides",
    "observation_envelopes",
    "music_artist",
    "music_listening_event",
    "music_profile_snapshot",
    "music_provider_account",
    "music_sync_run",
    "music_top_item_snapshot",
    "music_track",
    "music_track_artist",
    "policy_bundles",
    "policy_simulation_runs",
    "provider_route_decisions",
    "runtime_event_records",
    "runtime_delegation_edges",
    "runtime_delegation_locks",
    "runtime_tool_contract_baselines",
    "session_events",
    "state_topology_meta",
    "subagent_runs",
    "tool_calls",
]

MEMORY_TABLES = [
    "chief_of_staff_notes",
    "episodes",
    "episodic_events",
    "feedback",
    "insights",
    "institutional_memory_records",
    "long_term_memories",
    "memory_links",
    "memory_reorg_proposals",
    "memory_review_queue",
    "research_queue",
    "source_evidence_units",
    "working_memory",
]

KNOWLEDGE_TABLES = [
    "apple_mail_cache",
    "captures",
    "consent_records",
    "context_items",
    "decision_catalog",
    "decision_policies",
    "distilled_artifacts",
    "entity_registry",
    "evidence_links",
    "facts",
    "glossary_terms",
    "graph_edges",
    "graph_nodes",
    "indriya_sources",
    "ingest_sources",
    "knowledge_manan_records",
    "knowledge_nididhyasan_records",
    "knowledge_shravan_records",
    "lineage_links",
    "normalized_segments",
    "ontology_entities",
    "ontology_relations",
    "open_loop_items",
    "promotion_records",
    "person_identifiers",
    "person_merge_candidates",
    "person_observations",
    "person_relationships",
    "persons",
    "raw_artifacts",
    "registry_snapshots",
    "schema_registry",
    "segment_scores",
    "workflow_assets",
]

WORK_TABLES = [
    "action_cache",
    "agent_capabilities",
    "agent_manifests",
    "agent_prompt_packs",
    "agent_subagents",
    "agent_tasks",
    "agent_tools",
    "autotune_benchmark_candidates",
    "autotune_benchmark_cases",
    "autotune_confirmation_attempts",
    "autotune_ideas",
    "autotune_judge_results",
    "autotune_lane_health",
    "autotune_lane_state",
    "autotune_promotion_bundles",
    "autotune_runs",
    "autotune_sessions",
    "autotune_worktree_leases",
    "eval_cases",
    "eval_failures",
    "eval_runs",
    "environment_episodes",
    "environment_steps",
    "governed_actions",
    "improvement_batches",
    "improvement_cases",
    "improvement_decisions",
    "improvement_runs",
    "plan_artifacts",
    "project_dependencies",
    "project_knowledge_sources",
    "project_members",
    "project_milestones",
    "project_sessions",
    "projects",
    "quality_gate_decisions",
    "quality_harness_file_records",
    "quality_harness_runs",
    "quality_improvement_issues",
    "quality_replay_evidence_links",
    "quality_replay_cases",
    "quality_run_summaries",
    "quality_suite_summaries",
    "reports",
    "scheduled_tasks",
    "self_improvement_cycles",
    "self_improvement_experiments",
    "skill_registry",
    "task_graphs",
    "task_steps",
    "task_workspace_events",
    "task_workspaces",
    "workflow_run_events",
    "workflow_runs",
    "workflows",
    "workforce_lessons",
    "workforce_project_bindings",
    "workforce_role_runs",
    "workforce_runs",
    "workforce_specs",
]

TRAVEL_TABLES = [
    "loyalty_programs",
    "travel_events",
    "travel_goals",
    "travel_plans",
    "travel_preferences",
]

ANTAHKARANA_TABLES = [
    "ahamkara_profile",
    "ahamkara_social_graph",
    "antahkarana_impressions",
    "antahkarana_impulses",
    "chitta_memories",
    "chitta_tensions",
    "karma_ledger",
    "karma_next_actions",
    "manas_focus_history",
    "manas_salience_log",
    "prana_reminders",
    "sabha_deliberations",
    "sankalpa_goals",
]

TABLES_BY_DB: dict[StateDatabase, list[str]] = {
    StateDatabase.RUNTIME: RUNTIME_TABLES,
    StateDatabase.MEMORY: MEMORY_TABLES,
    StateDatabase.KNOWLEDGE: KNOWLEDGE_TABLES,
    StateDatabase.WORK: WORK_TABLES,
    StateDatabase.TRAVEL: TRAVEL_TABLES,
    StateDatabase.ANTAHKARANA: ANTAHKARANA_TABLES,
}

TABLE_TO_DB: dict[str, StateDatabase] = {
    table_name: db for db, names in TABLES_BY_DB.items() for table_name in names
}

_FTS_REBUILD_SQL: dict[StateDatabase, list[str]] = {
    StateDatabase.MEMORY: [
        """
        DELETE FROM ltm_fts;
        INSERT INTO ltm_fts(content, memory_id, category, status)
        SELECT content, memory_id, category, status
        FROM long_term_memories;
        """,
        """
        DELETE FROM insights_fts;
        INSERT INTO insights_fts(title, content, insight_id, insight_type, status)
        SELECT title, content, insight_id, insight_type, status
        FROM insights;
        """,
        """
        DELETE FROM source_evidence_fts;
        INSERT INTO source_evidence_fts(content, evidence_id, source_type, source_ref, anchor)
        SELECT content, evidence_id, source_type, source_ref, anchor
        FROM source_evidence_units;
        """,
    ],
    StateDatabase.KNOWLEDGE: [
        """
        DELETE FROM apple_mail_fts;
        INSERT INTO apple_mail_fts(subject, sender_name, sender_email, body_preview, body_text, message_id)
        SELECT subject, sender_name, sender_email, body_preview, body_text, message_id
        FROM apple_mail_cache;
        """,  # noqa: E501
    ],
}


@dataclass(frozen=True)
class SplitCheckResult:
    split_required: bool
    split_applied: bool
    state_dir: Path
    legacy_db_path: Path
    runtime_db_path: Path
    legacy_tables: list[str]
    db_sizes: dict[str, int]
    metadata: dict[str, Any]


def resolve_state_dir(path: str | Path | None = None) -> Path:
    if path is None:
        from brain.config import get_state_dir

        return get_state_dir()
    if str(path) == ":memory:":
        return Path(":memory:")
    candidate = Path(path).expanduser()
    if candidate.suffix == ".db":
        return candidate.parent
    return candidate


def db_path_for(
    db: StateDatabase,
    path: str | Path | None = None,
) -> Path:
    state_dir = resolve_state_dir(path)
    if str(state_dir) == ":memory:":
        return Path(":memory:")
    return state_dir / DB_FILENAMES[db]


def resolve_db_path(
    path: str | Path | None,
    db: StateDatabase,
) -> Path:
    if path is None:
        return db_path_for(db)
    if str(path) == ":memory:":
        return Path(":memory:")
    candidate = Path(path).expanduser()
    if candidate.suffix == ".db" and candidate.name == DB_FILENAMES[db]:
        return candidate
    return (
        candidate.parent / DB_FILENAMES[db]
        if candidate.suffix == ".db"
        else candidate / DB_FILENAMES[db]
    )


def state_db_for_table(table_name: str) -> StateDatabase:
    return TABLE_TO_DB[table_name]


def domain_migrations_dir(db: StateDatabase) -> Path:
    return Path(__file__).parent / "migrations" / db.value


def legacy_events_db_path(path: str | Path | None = None) -> Path:
    return resolve_state_dir(path) / LEGACY_EVENTS_DB


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _table_exists(conn: sqlite3.Connection, table_name: str, *, schema: str = "main") -> bool:
    row = conn.execute(
        f"SELECT 1 FROM {schema}.sqlite_master WHERE type='table' AND name = ? LIMIT 1",
        (table_name,),
    ).fetchone()
    return row is not None


def _table_columns(
    conn: sqlite3.Connection,
    table_name: str,
    *,
    schema: str = "main",
) -> list[str]:
    rows = conn.execute(f"PRAGMA {schema}.table_info({table_name})").fetchall()
    return [str(row[1]) for row in rows]


def _list_tables(conn: sqlite3.Connection, *, schema: str = "main") -> list[str]:
    rows = conn.execute(
        f"""
        SELECT name
        FROM {schema}.sqlite_master
        WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
        ORDER BY name
        """
    ).fetchall()
    return [str(row[0]) for row in rows]


def _ensure_topology_meta(runtime_db_path: Path) -> None:
    with sqlite3.connect(str(runtime_db_path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS state_topology_meta (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )


def _write_topology_meta(runtime_db_path: Path, key: str, value: Any) -> None:
    _ensure_topology_meta(runtime_db_path)
    with sqlite3.connect(str(runtime_db_path)) as conn:
        conn.execute(
            """
            INSERT INTO state_topology_meta (key, value_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = excluded.updated_at
            """,
            (key, json.dumps(value, ensure_ascii=True, sort_keys=True), _utc_now()),
        )


def read_topology_meta(runtime_db_path: Path) -> dict[str, Any]:
    if not runtime_db_path.exists():
        return {}
    with sqlite3.connect(str(runtime_db_path)) as conn:
        if not _table_exists(conn, "state_topology_meta"):
            return {}
        rows = conn.execute(
            "SELECT key, value_json FROM state_topology_meta ORDER BY key ASC"
        ).fetchall()
    out: dict[str, Any] = {}
    for key, value_json in rows:
        try:
            out[str(key)] = json.loads(str(value_json))
        except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            out[str(key)] = str(value_json)
    return out


def run_domain_migrations(path: str | Path | None = None) -> list[str]:
    from brain.antahkarana.db import ensure_schema
    from brain.db.migrator import Migrator

    applied: list[str] = []
    for db in (
        StateDatabase.RUNTIME,
        StateDatabase.MEMORY,
        StateDatabase.KNOWLEDGE,
        StateDatabase.WORK,
        StateDatabase.TRAVEL,
    ):
        db_path = db_path_for(db, path)
        migrator = Migrator(db_path, migrations_dir=domain_migrations_dir(db))
        applied.extend(f"{db.value}:{name}" for name in migrator.migrate())
    ensure_schema(db_path_for(StateDatabase.ANTAHKARANA, path))
    _ensure_topology_meta(db_path_for(StateDatabase.RUNTIME, path))
    return applied


def split_check(path: str | Path | None = None) -> SplitCheckResult:
    state_dir = resolve_state_dir(path)
    legacy_path = legacy_events_db_path(state_dir)
    runtime_path = db_path_for(StateDatabase.RUNTIME, state_dir)
    db_sizes = {
        filename: db_path_for(db, state_dir).stat().st_size
        for db, filename in DB_FILENAMES.items()
        if db_path_for(db, state_dir).exists()
    }
    metadata = read_topology_meta(runtime_path)
    legacy_tables: list[str] = []
    if legacy_path.exists():
        with sqlite3.connect(str(legacy_path)) as conn:
            legacy_tables = _list_tables(conn)
    split_applied = bool(
        metadata.get("topology_version") == TOPOLOGY_VERSION
        and metadata.get("split_migration", {}).get("applied") is True
    )
    split_required = bool(legacy_tables) and not split_applied
    return SplitCheckResult(
        split_required=split_required,
        split_applied=split_applied,
        state_dir=state_dir,
        legacy_db_path=legacy_path,
        runtime_db_path=runtime_path,
        legacy_tables=legacy_tables,
        db_sizes=db_sizes,
        metadata=metadata,
    )


def assert_split_ready(path: str | Path | None = None) -> None:
    status = split_check(path)
    if status.split_required:
        raise RuntimeError(
            "Legacy events.db still contains active state. Run `sb doctor split-state --apply` "
            "before using the split database topology."
        )


def _copy_table_from_legacy(
    conn: sqlite3.Connection,
    *,
    table_name: str,
) -> dict[str, int]:
    if not _table_exists(conn, table_name, schema="legacy"):
        return {"source": 0, "target": 0}
    dest_columns = _table_columns(conn, table_name, schema="main")
    src_columns = set(_table_columns(conn, table_name, schema="legacy"))
    columns = [column for column in dest_columns if column in src_columns]
    if not columns:
        return {"source": 0, "target": 0}
    column_sql = ", ".join(columns)
    source_count = int(conn.execute(f"SELECT COUNT(*) FROM legacy.{table_name}").fetchone()[0] or 0)
    conn.execute(
        f"""
        INSERT OR REPLACE INTO {table_name} ({column_sql})
        SELECT {column_sql}
        FROM legacy.{table_name}
        """
    )
    target_count = int(conn.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0] or 0)
    return {"source": source_count, "target": target_count}


def _rebuild_fts_if_needed(db: StateDatabase, db_path: Path) -> None:
    statements = _FTS_REBUILD_SQL.get(db, [])
    if not statements:
        return
    with sqlite3.connect(str(db_path)) as conn:
        for statement in statements:
            try:
                conn.executescript(statement)
            except (
                sqlite3.OperationalError
            ):  # silent-ok: fail-soft, surface via metric/log elsewhere
                continue


def _archive_legacy_events_db(legacy_path: Path) -> Path:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    archive_path = legacy_path.with_name(f"events.legacy.{timestamp}.db")
    shutil.move(str(legacy_path), str(archive_path))
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{legacy_path}{suffix}")
        if sidecar.exists():
            shutil.move(str(sidecar), str(archive_path.with_name(f"{archive_path.name}{suffix}")))
    return archive_path


def apply_split(path: str | Path | None = None) -> dict[str, Any]:
    state_dir = resolve_state_dir(path)
    legacy_path = legacy_events_db_path(state_dir)
    if not legacy_path.exists():
        raise FileNotFoundError(f"Legacy events DB not found: {legacy_path}")

    run_domain_migrations(state_dir)

    legacy_tables: set[str]
    with sqlite3.connect(str(legacy_path)) as legacy_conn:
        legacy_tables = set(_list_tables(legacy_conn))

    table_counts: dict[str, dict[str, int]] = {}
    for db in (
        StateDatabase.RUNTIME,
        StateDatabase.MEMORY,
        StateDatabase.KNOWLEDGE,
        StateDatabase.WORK,
        StateDatabase.TRAVEL,
        StateDatabase.ANTAHKARANA,
    ):
        target_path = db_path_for(db, state_dir)
        with sqlite3.connect(str(target_path)) as conn:
            conn.execute("PRAGMA foreign_keys=OFF")
            conn.execute("ATTACH DATABASE ? AS legacy", (str(legacy_path),))
            try:
                for table_name in TABLES_BY_DB[db]:
                    if table_name == "state_topology_meta":
                        continue
                    if table_name not in legacy_tables:
                        continue
                    table_counts[table_name] = _copy_table_from_legacy(conn, table_name=table_name)
                conn.commit()
            finally:
                conn.execute("DETACH DATABASE legacy")
        _rebuild_fts_if_needed(db, target_path)

    archive_path = _archive_legacy_events_db(legacy_path)
    runtime_db = db_path_for(StateDatabase.RUNTIME, state_dir)
    _write_topology_meta(runtime_db, "topology_version", TOPOLOGY_VERSION)
    _write_topology_meta(
        runtime_db,
        "split_migration",
        {
            "applied": True,
            "applied_at": _utc_now(),
            "legacy_archive_path": str(archive_path),
            "table_counts": table_counts,
        },
    )
    return {
        "state_dir": str(state_dir),
        "legacy_archive_path": str(archive_path),
        "table_counts": table_counts,
    }
