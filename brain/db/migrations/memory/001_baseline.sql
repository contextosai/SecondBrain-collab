CREATE TABLE IF NOT EXISTS chief_of_staff_notes (
    note_id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'active',
    title TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    priority REAL NOT NULL DEFAULT 0.5,
    source_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS episodes (
    episode_id TEXT PRIMARY KEY,
    episode_type TEXT NOT NULL,
    session_id TEXT,
    trace_id TEXT,
    title TEXT,
    summary TEXT,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS episodic_events (
    event_id TEXT PRIMARY KEY,
    episode_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    seq_no INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    actor TEXT NOT NULL,
    summary TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}',
    entities_json TEXT NOT NULL DEFAULT '[]',
    session_id TEXT,
    trace_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(episode_id) REFERENCES episodes(episode_id) ON DELETE CASCADE,
    UNIQUE(episode_id, seq_no)
);

CREATE TABLE IF NOT EXISTS feedback (
    feedback_id TEXT PRIMARY KEY,
    session_id TEXT,
    turn_id TEXT,
    feedback_type TEXT NOT NULL DEFAULT 'correction',
    context_summary TEXT NOT NULL DEFAULT '',
    correction TEXT NOT NULL DEFAULT '',
    original_response TEXT NOT NULL DEFAULT '',
    applied INTEGER NOT NULL DEFAULT 0,
    strategy_adjustment TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS insights (
    insight_id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'active',
    insight_type TEXT NOT NULL DEFAULT 'theme',
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL UNIQUE,
    importance REAL NOT NULL DEFAULT 0.5,
    source_episode_ids_json TEXT NOT NULL DEFAULT '[]',
    source_memory_ids_json TEXT NOT NULL DEFAULT '[]',
    entities_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS insights_fts USING fts5(
    title,
    content,
    insight_id UNINDEXED,
    insight_type UNINDEXED,
    status UNINDEXED
);

CREATE TABLE IF NOT EXISTS long_term_memories (
    memory_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    category TEXT NOT NULL,
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    importance REAL NOT NULL DEFAULT 0.5,
    access_count INTEGER NOT NULL DEFAULT 0,
    pinned INTEGER NOT NULL DEFAULT 0,
    source_type TEXT NOT NULL DEFAULT 'system_derived',
    source_episode_ids_json TEXT NOT NULL DEFAULT '[]',
    entities_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_accessed_at TEXT,
    UNIQUE(content_hash)
);

CREATE VIRTUAL TABLE IF NOT EXISTS ltm_fts USING fts5(
    content,
    memory_id UNINDEXED,
    category UNINDEXED,
    status UNINDEXED
);

CREATE TABLE IF NOT EXISTS memory_links (
    link_id TEXT PRIMARY KEY,
    from_id TEXT NOT NULL,
    to_id TEXT NOT NULL,
    link_type TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE(from_id, to_id, link_type)
);

CREATE TABLE IF NOT EXISTS research_queue (
    queue_id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'pending',
    priority INTEGER NOT NULL DEFAULT 5,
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

CREATE TABLE IF NOT EXISTS working_memory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    memory_type TEXT NOT NULL,
    key TEXT NOT NULL,
    content TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0.5,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    turn_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT,
    UNIQUE(session_id, memory_type, key)
);

CREATE TRIGGER IF NOT EXISTS insights_fts_delete AFTER DELETE ON insights BEGIN
    DELETE FROM insights_fts WHERE insight_id = old.insight_id;
END;

CREATE TRIGGER IF NOT EXISTS insights_fts_insert AFTER INSERT ON insights BEGIN
    INSERT INTO insights_fts(title, content, insight_id, insight_type, status)
    VALUES (new.title, new.content, new.insight_id, new.insight_type, new.status);
END;

CREATE TRIGGER IF NOT EXISTS insights_fts_update
AFTER UPDATE OF title, content, insight_type, status ON insights BEGIN
    DELETE FROM insights_fts WHERE insight_id = old.insight_id;
    INSERT INTO insights_fts(title, content, insight_id, insight_type, status)
    VALUES (new.title, new.content, new.insight_id, new.insight_type, new.status);
END;

CREATE TRIGGER IF NOT EXISTS ltm_fts_delete AFTER DELETE ON long_term_memories BEGIN
    DELETE FROM ltm_fts WHERE memory_id = old.memory_id;
END;

CREATE TRIGGER IF NOT EXISTS ltm_fts_insert AFTER INSERT ON long_term_memories BEGIN
    INSERT INTO ltm_fts(content, memory_id, category, status)
    VALUES (new.content, new.memory_id, new.category, new.status);
END;

CREATE TRIGGER IF NOT EXISTS ltm_fts_update AFTER UPDATE OF content, category, status ON long_term_memories BEGIN
    DELETE FROM ltm_fts WHERE memory_id = old.memory_id;
    INSERT INTO ltm_fts(content, memory_id, category, status)
    VALUES (new.content, new.memory_id, new.category, new.status);
END;
