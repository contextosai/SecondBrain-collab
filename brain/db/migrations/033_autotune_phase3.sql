CREATE TABLE IF NOT EXISTS autotune_confirmation_attempts (
    attempt_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    lane TEXT NOT NULL,
    mode TEXT NOT NULL,
    pack TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    primary_metric_value REAL,
    guard_metrics_json TEXT NOT NULL DEFAULT '{}',
    judge_summary_json TEXT,
    reason TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_autotune_confirmation_attempts_run
ON autotune_confirmation_attempts (run_id, started_at ASC);

CREATE INDEX IF NOT EXISTS idx_autotune_confirmation_attempts_lane
ON autotune_confirmation_attempts (lane, started_at DESC);
