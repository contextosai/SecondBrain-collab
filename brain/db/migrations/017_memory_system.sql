-- Memory system ledger: working memory, episodic memory, long-term memory, links, and FTS.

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

CREATE INDEX IF NOT EXISTS idx_working_memory_session ON working_memory(session_id);
CREATE INDEX IF NOT EXISTS idx_working_memory_session_updated ON working_memory(session_id, updated_at);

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

CREATE INDEX IF NOT EXISTS idx_episodes_session_started ON episodes(session_id, started_at);
CREATE INDEX IF NOT EXISTS idx_episodes_trace ON episodes(trace_id);
CREATE INDEX IF NOT EXISTS idx_episodes_type_started ON episodes(episode_type, started_at);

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

CREATE INDEX IF NOT EXISTS idx_episodic_events_episode_seq ON episodic_events(episode_id, seq_no);
CREATE INDEX IF NOT EXISTS idx_episodic_events_session_ts ON episodic_events(session_id, ts);
CREATE INDEX IF NOT EXISTS idx_episodic_events_type_ts ON episodic_events(event_type, ts);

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

CREATE INDEX IF NOT EXISTS idx_ltm_status_category ON long_term_memories(status, category);
CREATE INDEX IF NOT EXISTS idx_ltm_importance ON long_term_memories(importance);
CREATE INDEX IF NOT EXISTS idx_ltm_last_accessed ON long_term_memories(last_accessed_at);
CREATE INDEX IF NOT EXISTS idx_ltm_pinned_importance ON long_term_memories(pinned, importance);
CREATE INDEX IF NOT EXISTS idx_ltm_created_at ON long_term_memories(created_at);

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

CREATE INDEX IF NOT EXISTS idx_memory_links_from ON memory_links(from_id);
CREATE INDEX IF NOT EXISTS idx_memory_links_to ON memory_links(to_id);
CREATE INDEX IF NOT EXISTS idx_memory_links_type ON memory_links(link_type);

CREATE VIRTUAL TABLE IF NOT EXISTS ltm_fts USING fts5(
    content,
    memory_id UNINDEXED,
    category UNINDEXED,
    status UNINDEXED
);

CREATE TRIGGER IF NOT EXISTS ltm_fts_insert AFTER INSERT ON long_term_memories BEGIN
    INSERT INTO ltm_fts(content, memory_id, category, status)
    VALUES (new.content, new.memory_id, new.category, new.status);
END;

CREATE TRIGGER IF NOT EXISTS ltm_fts_update AFTER UPDATE OF content, category, status ON long_term_memories BEGIN
    DELETE FROM ltm_fts WHERE memory_id = old.memory_id;
    INSERT INTO ltm_fts(content, memory_id, category, status)
    VALUES (new.content, new.memory_id, new.category, new.status);
END;

CREATE TRIGGER IF NOT EXISTS ltm_fts_delete AFTER DELETE ON long_term_memories BEGIN
    DELETE FROM ltm_fts WHERE memory_id = old.memory_id;
END;

INSERT INTO ltm_fts(content, memory_id, category, status)
SELECT l.content, l.memory_id, l.category, l.status
FROM long_term_memories AS l
WHERE NOT EXISTS (
    SELECT 1
    FROM ltm_fts AS f
    WHERE f.memory_id = l.memory_id
);
