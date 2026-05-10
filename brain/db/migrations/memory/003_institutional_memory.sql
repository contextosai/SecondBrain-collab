CREATE TABLE IF NOT EXISTS institutional_memory_records (
    record_id TEXT PRIMARY KEY,
    statement TEXT NOT NULL,
    memory_type TEXT NOT NULL DEFAULT 'institutional',
    owner TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT 'institution',
    provenance_json TEXT NOT NULL DEFAULT '[]',
    confidence REAL NOT NULL DEFAULT 0.0,
    accepted_by_json TEXT NOT NULL DEFAULT '[]',
    challenged_by_json TEXT NOT NULL DEFAULT '[]',
    last_verified_at TEXT,
    ttl TEXT,
    protocol_id TEXT,
    source_trace_id TEXT,
    source_run_id TEXT,
    source_proposal_id TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_institutional_memory_records_created_at
ON institutional_memory_records(created_at DESC);

CREATE INDEX IF NOT EXISTS idx_institutional_memory_records_protocol
ON institutional_memory_records(protocol_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_institutional_memory_records_source_trace
ON institutional_memory_records(source_trace_id, created_at DESC);
