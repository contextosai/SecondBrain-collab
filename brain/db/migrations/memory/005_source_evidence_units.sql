CREATE TABLE IF NOT EXISTS source_evidence_units (
    evidence_id TEXT PRIMARY KEY,
    source_type TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    anchor TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    chunk_index INTEGER NOT NULL DEFAULT 0,
    chunk_count INTEGER NOT NULL DEFAULT 1,
    session_id TEXT,
    trace_id TEXT,
    artifact_id TEXT,
    capture_id TEXT,
    event_id TEXT,
    role TEXT,
    entities_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    source_created_at TEXT,
    UNIQUE(source_ref, chunk_index, content_hash)
);

CREATE INDEX IF NOT EXISTS idx_source_evidence_source
ON source_evidence_units(source_type, source_ref, chunk_index);

CREATE INDEX IF NOT EXISTS idx_source_evidence_session
ON source_evidence_units(session_id, updated_at);

CREATE INDEX IF NOT EXISTS idx_source_evidence_capture
ON source_evidence_units(capture_id, chunk_index);

CREATE VIRTUAL TABLE IF NOT EXISTS source_evidence_fts USING fts5(
    content,
    evidence_id UNINDEXED,
    source_type UNINDEXED,
    source_ref UNINDEXED,
    anchor UNINDEXED
);

CREATE TRIGGER IF NOT EXISTS source_evidence_fts_delete
AFTER DELETE ON source_evidence_units BEGIN
    DELETE FROM source_evidence_fts WHERE evidence_id = old.evidence_id;
END;

CREATE TRIGGER IF NOT EXISTS source_evidence_fts_insert
AFTER INSERT ON source_evidence_units BEGIN
    INSERT INTO source_evidence_fts(content, evidence_id, source_type, source_ref, anchor)
    VALUES (new.content, new.evidence_id, new.source_type, new.source_ref, new.anchor);
END;

CREATE TRIGGER IF NOT EXISTS source_evidence_fts_update
AFTER UPDATE OF content, source_type, source_ref, anchor ON source_evidence_units BEGIN
    DELETE FROM source_evidence_fts WHERE evidence_id = old.evidence_id;
    INSERT INTO source_evidence_fts(content, evidence_id, source_type, source_ref, anchor)
    VALUES (new.content, new.evidence_id, new.source_type, new.source_ref, new.anchor);
END;
