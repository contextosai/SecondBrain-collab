ALTER TABLE background_agent_sessions ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE background_agent_sessions ADD COLUMN max_retries INTEGER NOT NULL DEFAULT 0;
ALTER TABLE background_agent_sessions ADD COLUMN expires_at TEXT;
ALTER TABLE background_agent_sessions ADD COLUMN parent_session_id TEXT;
ALTER TABLE background_agent_sessions ADD COLUMN branch_source_event_id INTEGER;
ALTER TABLE background_agent_sessions ADD COLUMN branch_resume_cursor TEXT;

CREATE INDEX IF NOT EXISTS idx_background_agent_sessions_expiry
ON background_agent_sessions(expires_at);

CREATE INDEX IF NOT EXISTS idx_background_agent_sessions_parent
ON background_agent_sessions(parent_session_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS background_agent_artifacts (
    artifact_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    artifact_type TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    uri TEXT NOT NULL,
    media_type TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY(session_id) REFERENCES background_agent_sessions(session_id),
    UNIQUE(session_id, artifact_type, uri)
);

CREATE INDEX IF NOT EXISTS idx_background_agent_artifacts_session
ON background_agent_artifacts(session_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_background_agent_artifacts_type
ON background_agent_artifacts(artifact_type, created_at DESC);
