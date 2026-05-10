-- Memory promotion and distilled artifact support.

ALTER TABLE captures ADD COLUMN routing_decision TEXT NOT NULL DEFAULT 'raw_only';
ALTER TABLE captures ADD COLUMN promotion_state TEXT NOT NULL DEFAULT 'none';
ALTER TABLE captures ADD COLUMN utility_score REAL NOT NULL DEFAULT 0.0;
ALTER TABLE captures ADD COLUMN trust_score REAL NOT NULL DEFAULT 0.0;
ALTER TABLE captures ADD COLUMN durability_score REAL NOT NULL DEFAULT 0.0;
ALTER TABLE captures ADD COLUMN novelty_score REAL NOT NULL DEFAULT 0.0;
ALTER TABLE captures ADD COLUMN routing_reasons_json TEXT NOT NULL DEFAULT '[]';

CREATE TABLE IF NOT EXISTS distilled_artifacts (
    artifact_id TEXT PRIMARY KEY,
    capture_id TEXT NOT NULL,
    artifact_type TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0.5,
    utility_score REAL NOT NULL DEFAULT 0.0,
    trust_score REAL NOT NULL DEFAULT 0.0,
    durability_score REAL NOT NULL DEFAULT 0.0,
    novelty_score REAL NOT NULL DEFAULT 0.0,
    entities_json TEXT NOT NULL DEFAULT '[]',
    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(capture_id) REFERENCES captures(capture_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_distilled_artifacts_capture ON distilled_artifacts(capture_id);
CREATE INDEX IF NOT EXISTS idx_distilled_artifacts_type ON distilled_artifacts(artifact_type);
CREATE INDEX IF NOT EXISTS idx_distilled_artifacts_utility ON distilled_artifacts(utility_score);

CREATE TABLE IF NOT EXISTS open_loop_items (
    open_loop_id TEXT PRIMARY KEY,
    capture_id TEXT,
    artifact_id TEXT,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    owner TEXT,
    due_hint TEXT,
    priority REAL NOT NULL DEFAULT 0.5,
    entities_json TEXT NOT NULL DEFAULT '[]',
    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(capture_id) REFERENCES captures(capture_id) ON DELETE SET NULL,
    FOREIGN KEY(artifact_id) REFERENCES distilled_artifacts(artifact_id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_open_loop_items_status ON open_loop_items(status);
CREATE INDEX IF NOT EXISTS idx_open_loop_items_priority ON open_loop_items(priority);
