-- Integration registry and run history

CREATE TABLE IF NOT EXISTS integrations (
    integration_id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    integration_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    config_json TEXT NOT NULL DEFAULT '{}',
    last_success_at TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_integrations_type_status
ON integrations(integration_type, status);

CREATE TABLE IF NOT EXISTS integration_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL UNIQUE,
    integration_id TEXT NOT NULL,
    trigger TEXT NOT NULL DEFAULT 'manual',
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    stats_json TEXT,
    error_text TEXT,
    FOREIGN KEY(integration_id) REFERENCES integrations(integration_id)
);

CREATE INDEX IF NOT EXISTS idx_integration_runs_integration_started
ON integration_runs(integration_id, started_at DESC);
