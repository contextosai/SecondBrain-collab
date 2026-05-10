CREATE TABLE IF NOT EXISTS observation_envelopes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    occurred_at TEXT NOT NULL,
    surface TEXT NOT NULL,
    event_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ok',
    session_id TEXT NOT NULL DEFAULT '',
    turn_id TEXT NOT NULL DEFAULT '',
    trace_id TEXT NOT NULL DEFAULT '',
    parent_trace_id TEXT NOT NULL DEFAULT '',
    run_id TEXT NOT NULL DEFAULT '',
    agent_id TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    metrics_json TEXT NOT NULL DEFAULT '{}',
    refs_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_observation_envelopes_occurred_at
    ON observation_envelopes(occurred_at DESC);

CREATE INDEX IF NOT EXISTS idx_observation_envelopes_surface_event
    ON observation_envelopes(surface, event_type, occurred_at DESC);

CREATE INDEX IF NOT EXISTS idx_observation_envelopes_session_turn
    ON observation_envelopes(session_id, turn_id, occurred_at DESC);

CREATE INDEX IF NOT EXISTS idx_observation_envelopes_trace
    ON observation_envelopes(trace_id, occurred_at DESC);

CREATE INDEX IF NOT EXISTS idx_observation_envelopes_provider
    ON observation_envelopes(provider, occurred_at DESC);
