-- Autonomous intelligence phase 2: research queue + chief-of-staff notes.

CREATE TABLE IF NOT EXISTS research_queue (
    queue_id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'pending',             -- pending|running|completed|failed|cancelled
    priority INTEGER NOT NULL DEFAULT 5,                -- lower is higher priority
    topic TEXT NOT NULL,
    query_text TEXT NOT NULL DEFAULT '',
    query_hash TEXT NOT NULL DEFAULT '',
    trigger_type TEXT NOT NULL DEFAULT 'ignorance_signal',
    trigger_text TEXT NOT NULL DEFAULT '',
    session_id TEXT,
    source_event_id TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    patch_path TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    run_after TEXT NOT NULL DEFAULT (datetime('now')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_research_queue_status_run_after
ON research_queue(status, run_after, priority, created_at);

CREATE INDEX IF NOT EXISTS idx_research_queue_query_hash
ON research_queue(query_hash, status);

CREATE INDEX IF NOT EXISTS idx_research_queue_session
ON research_queue(session_id, created_at DESC);


CREATE TABLE IF NOT EXISTS chief_of_staff_notes (
    note_id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'active',              -- active|resolved|archived
    title TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    priority REAL NOT NULL DEFAULT 0.5,                 -- 0.0-1.0
    source_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chief_notes_status_priority
ON chief_of_staff_notes(status, priority DESC, created_at DESC);
