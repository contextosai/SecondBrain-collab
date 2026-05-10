CREATE TABLE IF NOT EXISTS quality_replay_cases (
    case_id TEXT PRIMARY KEY,
    source_quality_run_id TEXT NOT NULL,
    trace_id TEXT,
    session_id TEXT,
    route TEXT,
    lane TEXT,
    eval_family TEXT NOT NULL DEFAULT 'scenario',
    target_suite TEXT NOT NULL DEFAULT 'internal_replay',
    status TEXT NOT NULL DEFAULT 'proposed',
    priority REAL NOT NULL DEFAULT 0.0,
    failure_signatures_json TEXT NOT NULL DEFAULT '[]',
    case_json TEXT NOT NULL DEFAULT '{}',
    eval_run_id TEXT,
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    promoted_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_quality_replay_cases_status
ON quality_replay_cases(status, priority DESC, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_quality_replay_cases_source
ON quality_replay_cases(source_quality_run_id);

CREATE INDEX IF NOT EXISTS idx_quality_replay_cases_target_suite
ON quality_replay_cases(target_suite, status);
