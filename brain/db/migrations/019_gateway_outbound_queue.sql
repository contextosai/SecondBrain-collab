-- Durable outbound delivery queue for gateway sends with retry/backoff support.

CREATE TABLE IF NOT EXISTS gateway_outbound_queue (
    queue_id TEXT PRIMARY KEY,
    channel TEXT NOT NULL,
    peer_id TEXT NOT NULL,
    thread_id TEXT,
    text_payload TEXT NOT NULL,
    session_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    heartbeat_id TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    delivered_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_gateway_outbound_queue_due
ON gateway_outbound_queue(status, next_attempt_at, created_at);

CREATE INDEX IF NOT EXISTS idx_gateway_outbound_queue_session
ON gateway_outbound_queue(session_id, created_at);
