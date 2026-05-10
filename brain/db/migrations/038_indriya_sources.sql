CREATE TABLE IF NOT EXISTS indriya_sources (
    source_id TEXT PRIMARY KEY,
    profile_id TEXT NOT NULL UNIQUE,
    enabled INTEGER NOT NULL DEFAULT 0,
    display_name TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    config_json TEXT NOT NULL DEFAULT '{}',
    compute_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'idle',
    last_run_at TEXT,
    last_success_at TEXT,
    last_error TEXT,
    items_seen INTEGER NOT NULL DEFAULT 0,
    items_ingested INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_indriya_sources_enabled
ON indriya_sources(enabled, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_indriya_sources_status
ON indriya_sources(status, updated_at DESC);
