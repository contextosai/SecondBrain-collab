CREATE TABLE IF NOT EXISTS person_relationships (
    relationship_id TEXT PRIMARY KEY,
    from_person_id TEXT NOT NULL,
    to_entity_id TEXT NOT NULL,
    to_entity_type TEXT NOT NULL,
    relationship_type TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0.0,
    first_observed_at TEXT NOT NULL,
    last_observed_at TEXT NOT NULL,
    valid_from TEXT,
    valid_to TEXT,
    source_kind TEXT NOT NULL DEFAULT '',
    source_ref TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(from_person_id) REFERENCES persons(person_id) ON DELETE CASCADE,
    UNIQUE(from_person_id, to_entity_id, to_entity_type, relationship_type)
);

CREATE INDEX IF NOT EXISTS idx_person_relationships_from
ON person_relationships(from_person_id, relationship_type);
CREATE INDEX IF NOT EXISTS idx_person_relationships_to
ON person_relationships(to_entity_id, to_entity_type, relationship_type);
