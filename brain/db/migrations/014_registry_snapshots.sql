CREATE TABLE IF NOT EXISTS registry_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL,
    snapshot_name TEXT NOT NULL DEFAULT 'active',
    payload_json TEXT NOT NULL,
    source TEXT,
    description TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(scope, snapshot_name)
);

CREATE INDEX IF NOT EXISTS idx_registry_snapshots_scope_name
    ON registry_snapshots(scope, snapshot_name);
