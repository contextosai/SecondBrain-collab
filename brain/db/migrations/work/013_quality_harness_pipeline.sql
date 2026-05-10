CREATE TABLE IF NOT EXISTS quality_harness_runs (
    run_id TEXT PRIMARY KEY,
    stage TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    started_at TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT,
    config_json TEXT NOT NULL DEFAULT '{}',
    stats_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_quality_harness_runs_stage_status
ON quality_harness_runs(stage, status, started_at DESC);

CREATE TABLE IF NOT EXISTS quality_harness_file_records (
    path TEXT PRIMARY KEY,
    file_hash TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    candidates_json TEXT NOT NULL DEFAULT '[]',
    findings_json TEXT NOT NULL DEFAULT '[]',
    analysis_history_json TEXT NOT NULL DEFAULT '[]',
    git_info_json TEXT NOT NULL DEFAULT '{}',
    locked_by_run_id TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_quality_harness_file_records_status
ON quality_harness_file_records(status, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_quality_harness_file_records_lock
ON quality_harness_file_records(locked_by_run_id);
