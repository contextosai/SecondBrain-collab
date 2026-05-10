-- Legacy DBs may predate A2A tables; baseline 001 creates this, but partial
-- hand-migrated DBs (e.g. tests) may only have chat tables before migration 006.
CREATE TABLE IF NOT EXISTS a2a_messages (
    message_id TEXT PRIMARY KEY,
    from_agent TEXT NOT NULL,
    to_agent TEXT NOT NULL,
    task TEXT NOT NULL,
    payload_json TEXT,
    correlation_id TEXT,
    ttl_seconds INTEGER NOT NULL DEFAULT 300,
    attempt INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    error_json TEXT,
    result_json TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    acked_at TEXT
);

ALTER TABLE a2a_messages ADD COLUMN status_updated_at TEXT;

UPDATE a2a_messages
SET status_updated_at = COALESCE(acked_at, created_at)
WHERE status_updated_at IS NULL;

CREATE TABLE IF NOT EXISTS a2a_push_notification_configs (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    url TEXT NOT NULL,
    token TEXT,
    authentication_json TEXT,
    metadata_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_a2a_push_configs_task
ON a2a_push_notification_configs(task_id, updated_at DESC);
