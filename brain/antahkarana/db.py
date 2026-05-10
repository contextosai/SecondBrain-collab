"""Antahkarana Stack — database schema and migrations.

All tables use CREATE TABLE IF NOT EXISTS — purely additive, no destructive migrations.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Generator

_SCHEMA_SQL = """
-- Impulse audit trail
CREATE TABLE IF NOT EXISTS antahkarana_impulses (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    target TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload_json TEXT,
    trace_id TEXT,
    priority REAL DEFAULT 0.5,
    ttl_ms INTEGER DEFAULT 30000,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_ak_impulses_trace ON antahkarana_impulses(trace_id);
CREATE INDEX IF NOT EXISTS idx_ak_impulses_kind ON antahkarana_impulses(kind);
CREATE INDEX IF NOT EXISTS idx_ak_impulses_created ON antahkarana_impulses(created_at);

-- Impression (residue) log
CREATE TABLE IF NOT EXISTS antahkarana_impressions (
    id TEXT PRIMARY KEY,
    impulse_id TEXT REFERENCES antahkarana_impulses(id),
    layer TEXT NOT NULL,
    outcome TEXT NOT NULL,
    residue_json TEXT,
    confidence REAL,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_ak_impressions_impulse ON antahkarana_impressions(impulse_id);
CREATE INDEX IF NOT EXISTS idx_ak_impressions_layer ON antahkarana_impressions(layer);

-- Manas: salience log
CREATE TABLE IF NOT EXISTS manas_salience_log (
    id TEXT PRIMARY KEY,
    impulse_id TEXT,
    scores_json TEXT,
    final_score REAL,
    outcome TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);

-- Manas: focus history
CREATE TABLE IF NOT EXISTS manas_focus_history (
    id TEXT PRIMARY KEY,
    impulse_id TEXT,
    score REAL,
    started_at TEXT,
    ended_at TEXT,
    displaced_by TEXT
);

-- Chitta: multi-store memories
CREATE TABLE IF NOT EXISTS chitta_memories (
    id TEXT PRIMARY KEY,
    store_type TEXT NOT NULL,
    content TEXT NOT NULL,
    metadata_json TEXT,
    importance REAL DEFAULT 0.5,
    decay_rate REAL DEFAULT 0.01,
    last_accessed TEXT,
    access_count INTEGER DEFAULT 0,
    strength REAL DEFAULT 1.0,
    source_impulse_id TEXT,
    consolidated_from TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_chitta_store_type ON chitta_memories(store_type);
CREATE INDEX IF NOT EXISTS idx_chitta_strength ON chitta_memories(strength);

-- Ahamkara: self-model profile
CREATE TABLE IF NOT EXISTS ahamkara_profile (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    field TEXT NOT NULL,
    content TEXT NOT NULL,
    confidence REAL DEFAULT 0.5,
    source TEXT,
    active INTEGER DEFAULT 1,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_ahamkara_field ON ahamkara_profile(field);

-- Ahamkara: social graph
CREATE TABLE IF NOT EXISTS ahamkara_social_graph (
    id TEXT PRIMARY KEY,
    person TEXT NOT NULL,
    relationship TEXT,
    strength REAL DEFAULT 0.5,
    last_interaction TEXT,
    context TEXT
);

-- Karma: action-outcome ledger
CREATE TABLE IF NOT EXISTS karma_ledger (
    id TEXT PRIMARY KEY,
    action_type TEXT NOT NULL,
    input_summary TEXT,
    output_summary TEXT,
    outcome TEXT DEFAULT 'unknown',
    confidence REAL,
    user_feedback TEXT,
    regret INTEGER DEFAULT 0,
    lesson TEXT,
    trace_id TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_karma_outcome ON karma_ledger(outcome);
CREATE INDEX IF NOT EXISTS idx_karma_trace ON karma_ledger(trace_id);
CREATE INDEX IF NOT EXISTS idx_karma_created ON karma_ledger(created_at);

-- Karma: next-action queue (concrete follow-ups from lessons/regrets)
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
);
CREATE INDEX IF NOT EXISTS idx_karma_actions_status ON karma_next_actions(status);
CREATE INDEX IF NOT EXISTS idx_karma_actions_karma ON karma_next_actions(karma_id);
CREATE INDEX IF NOT EXISTS idx_karma_actions_due ON karma_next_actions(due_date);

-- Sankalpa: goal registry
CREATE TABLE IF NOT EXISTS sankalpa_goals (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    parent_id TEXT,
    status TEXT DEFAULT 'active',
    priority REAL DEFAULT 0.5,
    deadline TEXT,
    success_criteria_json TEXT,
    progress REAL DEFAULT 0.0,
    related_projects_json TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_sankalpa_status ON sankalpa_goals(status);

-- Chitta: tension tracker (conflicting memories)
CREATE TABLE IF NOT EXISTS chitta_tensions (
    id TEXT PRIMARY KEY,
    memory_a_id TEXT NOT NULL,
    memory_b_id TEXT NOT NULL,
    description TEXT NOT NULL,
    severity REAL DEFAULT 0.5,
    resolved INTEGER DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_chitta_tensions_resolved ON chitta_tensions(resolved);

-- Sabha: deliberation audit log
CREATE TABLE IF NOT EXISTS sabha_deliberations (
    id TEXT PRIMARY KEY,
    impulse_id TEXT,
    approved INTEGER NOT NULL,
    consensus_score REAL,
    votes_json TEXT,
    dissents_json TEXT,
    debate_json TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_sabha_delib_impulse ON sabha_deliberations(impulse_id);

-- Bhava Monitor: functional state trace (local-turn scope, expires fast)
CREATE TABLE IF NOT EXISTS bhava_states (
    id TEXT PRIMARY KEY,
    trace_id TEXT NOT NULL,
    phase TEXT NOT NULL,
    scores_json TEXT,
    triggers_json TEXT,
    recommended_actions_json TEXT,
    hard_gated INTEGER DEFAULT 0,
    gate_reason TEXT,
    recovery_mode TEXT,
    confidence REAL,
    expires_after_turns INTEGER DEFAULT 2,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_bhava_trace ON bhava_states(trace_id);
CREATE INDEX IF NOT EXISTS idx_bhava_created ON bhava_states(created_at);
CREATE INDEX IF NOT EXISTS idx_bhava_hard_gated ON bhava_states(hard_gated);

-- Atman: persistent self-narrative composed from Karma + Chitta + Sankalpa
CREATE TABLE IF NOT EXISTS atman_narratives (
    id TEXT PRIMARY KEY,
    trace_id TEXT,
    mode TEXT NOT NULL,
    theme TEXT NOT NULL,
    arc TEXT NOT NULL,
    tensions_json TEXT,
    priors_json TEXT,
    inputs_json TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_atman_narratives_created ON atman_narratives(created_at);
CREATE INDEX IF NOT EXISTS idx_atman_narratives_trace ON atman_narratives(trace_id);

-- Buddhi: deep-think judgments (Opus-4.7 extended-thinking slow path)
CREATE TABLE IF NOT EXISTS buddhi_deep_thinks (
    id TEXT PRIMARY KEY,
    trace_id TEXT,
    query TEXT NOT NULL,
    hypothesis TEXT NOT NULL,
    verdict TEXT NOT NULL,
    confidence REAL,
    score_before REAL,
    score_after REAL,
    score_adjustment REAL,
    alignment_check TEXT,
    guard_triggered INTEGER DEFAULT 0,
    key_reason TEXT,
    rationale TEXT,
    tensions_addressed_json TEXT,
    tensions_introduced_json TEXT,
    thinking_text TEXT,
    narrative_theme TEXT,
    budget_tokens INTEGER DEFAULT 0,
    used_thinking INTEGER DEFAULT 0,
    provider_name TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_buddhi_deep_created ON buddhi_deep_thinks(created_at);
CREATE INDEX IF NOT EXISTS idx_buddhi_deep_trace ON buddhi_deep_thinks(trace_id);

-- Prana: deferred impulse reminders
CREATE TABLE IF NOT EXISTS prana_reminders (
    id TEXT PRIMARY KEY,
    impulse_json TEXT NOT NULL,
    reason TEXT,
    retry_at TEXT NOT NULL,
    attempts INTEGER DEFAULT 0,
    completed INTEGER DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_prana_reminders_retry ON prana_reminders(retry_at);
CREATE INDEX IF NOT EXISTS idx_prana_reminders_completed ON prana_reminders(completed);
"""

# Columns added after initial schema — purely additive.
_CHITTA_NEW_COLUMNS = [
    ("valence", "REAL DEFAULT 0.0"),
    ("arousal", "REAL DEFAULT 0.5"),
    ("emotional_tags", "TEXT"),
    ("summary_of", "TEXT"),  # comma-separated ids this memory summarises
    ("superseded", "INTEGER DEFAULT 0"),  # 1 = replaced by a summary
]

_KARMA_NEW_COLUMNS = [
    ("purified", "INTEGER DEFAULT 0"),  # 1 = regret neutralized through good deeds
]


def _add_column_if_missing(
    conn: sqlite3.Connection,
    table: str,
    column: str,
    col_type: str,
) -> None:
    """Add a column to *table* if it doesn't already exist (SQLite)."""
    cur = conn.execute(f"PRAGMA table_info({table})")
    existing = {row[1] for row in cur.fetchall()}
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}")


@contextmanager
def get_connection(db_path: Path | str) -> Generator[sqlite3.Connection, None, None]:
    """Open a WAL-mode SQLite connection with optimal pragmas.

    Usage::

        with get_connection(db_path) as conn:
            conn.execute(...)
            conn.commit()
    """
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def ensure_schema(db_path: Path | str) -> None:
    """Create all Antahkarana tables if they don't exist."""
    with get_connection(db_path) as conn:
        conn.executescript(_SCHEMA_SQL)
        # Additive column migrations for chitta_memories
        for col_name, col_type in _CHITTA_NEW_COLUMNS:
            _add_column_if_missing(conn, "chitta_memories", col_name, col_type)
        # Additive column migrations for karma_ledger
        for col_name, col_type in _KARMA_NEW_COLUMNS:
            _add_column_if_missing(conn, "karma_ledger", col_name, col_type)
        conn.commit()
