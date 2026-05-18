-- Persist observed and approved runtime delegation topology edges.

CREATE TABLE IF NOT EXISTS runtime_delegation_edges (
    edge_id TEXT PRIMARY KEY,
    scope TEXT NOT NULL DEFAULT 'default',
    source_kind TEXT NOT NULL,
    source_id TEXT NOT NULL,
    target_kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    relation TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'observed',
    observed_count INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    approved_by TEXT NOT NULL DEFAULT '',
    approved_reason TEXT NOT NULL DEFAULT '',
    approved_at TEXT,
    first_observed_at TEXT NOT NULL,
    last_observed_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_runtime_delegation_edges_key
ON runtime_delegation_edges(
    scope,
    source_kind,
    source_id,
    target_kind,
    target_id,
    relation
);

CREATE INDEX IF NOT EXISTS idx_runtime_delegation_edges_scope_status
ON runtime_delegation_edges(scope, status, updated_at DESC);

CREATE TABLE IF NOT EXISTS runtime_delegation_locks (
    scope TEXT PRIMARY KEY,
    locked INTEGER NOT NULL DEFAULT 0,
    locked_by TEXT NOT NULL DEFAULT '',
    lock_reason TEXT NOT NULL DEFAULT '',
    locked_at TEXT,
    updated_at TEXT NOT NULL
);
