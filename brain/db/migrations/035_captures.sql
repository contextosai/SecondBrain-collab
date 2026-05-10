-- Capture store: universal capture envelope for all ingestion sources.
-- Supports the Input OS pipeline (sb note, sb clip, sb meet, sb ingest).

CREATE TABLE IF NOT EXISTS captures (
    capture_id     TEXT PRIMARY KEY,
    captured_at    TEXT NOT NULL,
    source_type    TEXT NOT NULL,
    source_ref     TEXT,
    title_hint     TEXT,
    raw_text       TEXT,
    checksum       TEXT,
    user_intent    TEXT NOT NULL DEFAULT 'unknown',
    tags_json      TEXT NOT NULL DEFAULT '[]',
    project_hint   TEXT,
    people_json    TEXT NOT NULL DEFAULT '[]',
    metadata_json  TEXT NOT NULL DEFAULT '{}',
    status         TEXT NOT NULL DEFAULT 'received',
    failure_reason TEXT,
    note_id        TEXT,
    vault_path     TEXT,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_captures_status ON captures(status);
CREATE INDEX IF NOT EXISTS idx_captures_checksum ON captures(checksum);
CREATE INDEX IF NOT EXISTS idx_captures_captured_at ON captures(captured_at);
