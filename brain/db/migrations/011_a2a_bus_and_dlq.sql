-- A2A bus queue + DLQ + agent cards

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

CREATE INDEX IF NOT EXISTS idx_a2a_messages_queue
ON a2a_messages(to_agent, status, created_at);

CREATE INDEX IF NOT EXISTS idx_a2a_messages_expires
ON a2a_messages(expires_at);

CREATE TABLE IF NOT EXISTS a2a_dlq (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id TEXT NOT NULL,
    from_agent TEXT NOT NULL,
    to_agent TEXT NOT NULL,
    task TEXT NOT NULL,
    payload_json TEXT,
    correlation_id TEXT,
    attempt INTEGER NOT NULL,
    error TEXT,
    moved_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_a2a_dlq_moved
ON a2a_dlq(moved_at DESC);

CREATE TABLE IF NOT EXISTS a2a_agent_cards (
    agent_id TEXT PRIMARY KEY,
    card_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
