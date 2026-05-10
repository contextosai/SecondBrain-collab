CREATE TABLE IF NOT EXISTS autotune_runs (
    run_id TEXT PRIMARY KEY,
    lane TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    parent_commit TEXT NOT NULL,
    candidate_commit TEXT NOT NULL,
    candidate_branch TEXT,
    primary_metric_name TEXT NOT NULL,
    primary_metric_value REAL,
    guard_metrics_json TEXT NOT NULL DEFAULT '{}',
    idea_summary TEXT NOT NULL,
    diff_summary_json TEXT NOT NULL DEFAULT '[]',
    diff_text TEXT,
    files_touched_json TEXT NOT NULL DEFAULT '[]',
    lines_added INTEGER NOT NULL DEFAULT 0,
    lines_removed INTEGER NOT NULL DEFAULT 0,
    token_usage INTEGER,
    model TEXT,
    duration_sec REAL NOT NULL DEFAULT 0,
    failure_reason TEXT,
    baseline_primary_value REAL,
    raw_primary_gain REAL,
    effective_primary_gain REAL,
    complexity_penalty REAL,
    artifact_path TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_autotune_runs_lane_started_at
ON autotune_runs (lane, started_at DESC);

CREATE TABLE IF NOT EXISTS autotune_lane_state (
    lane TEXT PRIMARY KEY,
    baseline_primary_value REAL,
    best_primary_value REAL,
    best_run_id TEXT,
    accepted_commit TEXT,
    accepted_branch TEXT,
    last_run_id TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
