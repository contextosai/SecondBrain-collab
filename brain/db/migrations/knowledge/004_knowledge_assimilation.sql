CREATE TABLE IF NOT EXISTS knowledge_shravan_records (
    shravan_id TEXT PRIMARY KEY,
    capture_id TEXT UNIQUE,
    source_type TEXT NOT NULL,
    source_title TEXT NOT NULL,
    source_authority TEXT NOT NULL DEFAULT 'unknown',
    source_lineage TEXT,
    source_ref TEXT,
    trust_score REAL NOT NULL DEFAULT 0.0,
    freshness_score REAL NOT NULL DEFAULT 0.5,
    relevance_score REAL NOT NULL DEFAULT 0.5,
    raw_content TEXT NOT NULL,
    initial_summary TEXT NOT NULL,
    why_it_matters TEXT NOT NULL,
    open_questions_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_knowledge_shravan_capture
ON knowledge_shravan_records(capture_id);

CREATE INDEX IF NOT EXISTS idx_knowledge_shravan_source
ON knowledge_shravan_records(source_type, source_authority);

CREATE TABLE IF NOT EXISTS knowledge_manan_records (
    manan_id TEXT PRIMARY KEY,
    shravan_id TEXT NOT NULL,
    core_claims_json TEXT NOT NULL DEFAULT '[]',
    questions_json TEXT NOT NULL DEFAULT '[]',
    counterpoints_json TEXT NOT NULL DEFAULT '[]',
    connections_json TEXT NOT NULL DEFAULT '[]',
    resolved_understanding TEXT NOT NULL,
    principles_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(shravan_id) REFERENCES knowledge_shravan_records(shravan_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_knowledge_manan_shravan
ON knowledge_manan_records(shravan_id);

CREATE TABLE IF NOT EXISTS knowledge_nididhyasan_records (
    nididhyasan_id TEXT PRIMARY KEY,
    manan_id TEXT NOT NULL,
    implementation_type TEXT NOT NULL,
    action_json TEXT NOT NULL DEFAULT '{}',
    practice_loop_json TEXT NOT NULL DEFAULT '{}',
    memory_upgrade_json TEXT NOT NULL DEFAULT '{}',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(manan_id) REFERENCES knowledge_manan_records(manan_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_knowledge_nididhyasan_manan
ON knowledge_nididhyasan_records(manan_id);
