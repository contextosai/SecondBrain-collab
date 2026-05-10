CREATE TABLE IF NOT EXISTS subagent_runs (
    agent_id TEXT PRIMARY KEY,
    parent_session_id TEXT,
    parent_run_id TEXT,
    name TEXT NOT NULL DEFAULT '',
    task TEXT NOT NULL DEFAULT '',
    agent_type TEXT NOT NULL DEFAULT 'default',
    lane TEXT NOT NULL DEFAULT 'default',
    status TEXT NOT NULL,
    config_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT NOT NULL DEFAULT '{}',
    output TEXT,
    error TEXT,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    last_event_type TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    completed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_subagent_runs_parent_session
ON subagent_runs(parent_session_id, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_subagent_runs_status
ON subagent_runs(status, updated_at DESC);
