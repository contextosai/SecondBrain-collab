CREATE TABLE IF NOT EXISTS background_agent_sessions (
    session_id TEXT PRIMARY KEY,
    engine TEXT NOT NULL,
    runner_kind TEXT NOT NULL DEFAULT 'chat',
    status TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    goal TEXT NOT NULL,
    cwd TEXT,
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    web_mode TEXT NOT NULL DEFAULT 'auto',
    top_k INTEGER NOT NULL DEFAULT 8,
    agent_profile TEXT NOT NULL DEFAULT '',
    permission_mode TEXT NOT NULL DEFAULT '',
    approval_mode TEXT NOT NULL DEFAULT '',
    think_level TEXT NOT NULL DEFAULT '',
    task_graph_id TEXT,
    workspace_id TEXT,
    approval_request_id TEXT,
    process_id INTEGER,
    last_heartbeat_at TEXT,
    last_error TEXT,
    last_output TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    ended_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_background_agent_sessions_status
ON background_agent_sessions(status, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_background_agent_sessions_engine
ON background_agent_sessions(engine, status, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_background_agent_sessions_heartbeat
ON background_agent_sessions(last_heartbeat_at);

CREATE TABLE IF NOT EXISTS background_agent_checkpoints (
    checkpoint_id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    checkpoint_type TEXT NOT NULL DEFAULT 'state',
    status TEXT NOT NULL DEFAULT '',
    summary_text TEXT NOT NULL DEFAULT '',
    context_json TEXT NOT NULL DEFAULT '{}',
    engine_payload_json TEXT NOT NULL DEFAULT '{}',
    resume_cursor TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY(session_id) REFERENCES background_agent_sessions(session_id),
    UNIQUE(session_id, sequence)
);

CREATE INDEX IF NOT EXISTS idx_background_agent_checkpoints_session
ON background_agent_checkpoints(session_id, sequence DESC);
