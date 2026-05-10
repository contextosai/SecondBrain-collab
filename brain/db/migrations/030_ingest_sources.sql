-- Ingest source registry: remembers root paths from sb ingest runs
-- and supports automatic refresh scheduling.

CREATE TABLE IF NOT EXISTS ingest_sources (
    source_id INTEGER PRIMARY KEY AUTOINCREMENT,
    root_path TEXT NOT NULL UNIQUE,
    label TEXT,
    recursive INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    refresh_interval_minutes INTEGER NOT NULL DEFAULT 30,
    added_at TEXT NOT NULL DEFAULT (datetime('now')),
    last_refreshed_at TEXT,
    last_refresh_files INTEGER NOT NULL DEFAULT 0,
    last_refresh_chunks INTEGER NOT NULL DEFAULT 0,
    last_refresh_skipped INTEGER NOT NULL DEFAULT 0,
    last_refresh_errors INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_ingest_sources_enabled ON ingest_sources(enabled);
