-- Durable inbound idempotency cache for gateway channels.

CREATE TABLE IF NOT EXISTS gateway_inbound_dedupe (
    dedupe_key TEXT PRIMARY KEY,
    request_fingerprint TEXT NOT NULL,
    channel TEXT NOT NULL,
    peer_id TEXT NOT NULL,
    thread_id TEXT,
    response_text TEXT NOT NULL,
    session_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    approval_request_id TEXT,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    expires_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_gateway_inbound_dedupe_expires
ON gateway_inbound_dedupe(expires_at);
