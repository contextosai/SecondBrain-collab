CREATE TABLE IF NOT EXISTS improvement_batches (
    batch_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,
    real_session_limit INTEGER NOT NULL DEFAULT 25,
    recent_event_limit INTEGER NOT NULL DEFAULT 50,
    synthetic_guards_json TEXT NOT NULL DEFAULT '[]',
    synthetic_pack TEXT NOT NULL DEFAULT 'smoke',
    notes TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS improvement_cases (
    improvement_case_id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    source_candidate_id TEXT,
    synthetic_suite_name TEXT,
    synthetic_case_id TEXT,
    guard_only INTEGER NOT NULL DEFAULT 0,
    route TEXT NOT NULL,
    route_reason TEXT NOT NULL,
    route_confidence REAL NOT NULL DEFAULT 1.0,
    priority_score REAL NOT NULL DEFAULT 0,
    auto_runnable INTEGER NOT NULL DEFAULT 0,
    lane TEXT,
    query TEXT NOT NULL,
    severity INTEGER NOT NULL DEFAULT 1,
    failure_type TEXT,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    tags_json TEXT NOT NULL DEFAULT '[]',
    replay_artifact_path TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_improvement_cases_batch_priority
ON improvement_cases (batch_id, guard_only, priority_score DESC, created_at DESC);

CREATE TABLE IF NOT EXISTS improvement_decisions (
    decision_id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    improvement_case_id TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    decision TEXT NOT NULL,
    decided_by TEXT NOT NULL DEFAULT 'manual',
    notes TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_improvement_decisions_case
ON improvement_decisions (batch_id, improvement_case_id);

CREATE TABLE IF NOT EXISTS improvement_runs (
    run_id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    artifacts_dir TEXT NOT NULL,
    intake_path TEXT NOT NULL,
    report_json TEXT NOT NULL,
    artifact_path TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_improvement_batches_created
ON improvement_batches (created_at DESC);

CREATE INDEX IF NOT EXISTS idx_improvement_runs_batch_created
ON improvement_runs (batch_id, created_at DESC);
