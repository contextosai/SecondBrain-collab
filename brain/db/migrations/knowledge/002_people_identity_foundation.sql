CREATE TABLE IF NOT EXISTS persons (
    person_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    normalized_name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    source_confidence REAL NOT NULL DEFAULT 0.0,
    last_seen_at TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_persons_display_name ON persons(display_name);
CREATE INDEX IF NOT EXISTS idx_persons_normalized_name ON persons(normalized_name);
CREATE INDEX IF NOT EXISTS idx_persons_status ON persons(status);

CREATE TABLE IF NOT EXISTS person_identifiers (
    identifier_id TEXT PRIMARY KEY,
    person_id TEXT NOT NULL,
    identifier_type TEXT NOT NULL,
    normalized_value TEXT NOT NULL,
    raw_value TEXT,
    is_verified INTEGER NOT NULL DEFAULT 0,
    source_kind TEXT NOT NULL DEFAULT '',
    source_ref TEXT,
    confidence REAL NOT NULL DEFAULT 0.0,
    valid_from TEXT,
    valid_to TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(person_id) REFERENCES persons(person_id) ON DELETE CASCADE,
    UNIQUE(person_id, identifier_type, normalized_value)
);

CREATE INDEX IF NOT EXISTS idx_person_identifiers_person ON person_identifiers(person_id);
CREATE INDEX IF NOT EXISTS idx_person_identifiers_lookup
ON person_identifiers(identifier_type, normalized_value);

CREATE TABLE IF NOT EXISTS person_observations (
    observation_id TEXT PRIMARY KEY,
    person_id TEXT,
    observation_type TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    source_ref TEXT,
    observed_name TEXT,
    observed_value TEXT,
    confidence REAL NOT NULL DEFAULT 0.0,
    observed_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(person_id) REFERENCES persons(person_id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_person_observations_person ON person_observations(person_id);
CREATE INDEX IF NOT EXISTS idx_person_observations_source
ON person_observations(source_kind, source_ref);

CREATE TABLE IF NOT EXISTS person_merge_candidates (
    candidate_id TEXT PRIMARY KEY,
    candidate_kind TEXT NOT NULL,
    owner_text TEXT NOT NULL,
    normalized_owner TEXT NOT NULL DEFAULT '',
    extracted_email TEXT,
    matched_person_id TEXT,
    score REAL NOT NULL DEFAULT 0.0,
    rationale TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    source_kind TEXT NOT NULL DEFAULT '',
    source_ref TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(matched_person_id) REFERENCES persons(person_id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_person_merge_candidates_status
ON person_merge_candidates(status, candidate_kind);
CREATE INDEX IF NOT EXISTS idx_person_merge_candidates_matched
ON person_merge_candidates(matched_person_id);
