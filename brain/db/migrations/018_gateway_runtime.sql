-- Gateway runtime tables: identity links, structured session events, and approvals.

CREATE TABLE IF NOT EXISTS identities (
    person_id TEXT NOT NULL,
    channel TEXT NOT NULL,
    external_peer_id TEXT NOT NULL,
    verified INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    PRIMARY KEY (channel, external_peer_id)
);

CREATE INDEX IF NOT EXISTS idx_identities_person_id ON identities(person_id);

CREATE TABLE IF NOT EXISTS session_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    type TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_session_events_session_event
ON session_events(session_id, event_id);

CREATE INDEX IF NOT EXISTS idx_session_events_ts ON session_events(ts);

CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    command_pattern TEXT NOT NULL,
    decision TEXT NOT NULL,
    scope TEXT NOT NULL,
    scope_id TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_approvals_scope
ON approvals(scope, scope_id, created_at DESC);

-- Backward-compatibility table name retained for older codepaths.
CREATE TABLE IF NOT EXISTS command_approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    command_pattern TEXT NOT NULL,
    decision TEXT NOT NULL,
    scope TEXT NOT NULL,
    scope_id TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_command_approvals_scope
ON command_approvals(scope, scope_id, created_at DESC);

CREATE TABLE IF NOT EXISTS approval_requests (
    request_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    resolved_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_approval_requests_status_created
ON approval_requests(status, created_at DESC);
