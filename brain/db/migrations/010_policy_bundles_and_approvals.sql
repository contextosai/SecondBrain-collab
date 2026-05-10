-- Policy bundle persistence and approval gate records

CREATE TABLE IF NOT EXISTS policy_bundles (
    bundle_id TEXT PRIMARY KEY,
    version INTEGER NOT NULL DEFAULT 1,
    priority INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    definition_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_policy_bundles_status_priority
ON policy_bundles(status, priority DESC);

CREATE TABLE IF NOT EXISTS approval_records (
    approval_id TEXT PRIMARY KEY,
    subject_id TEXT NOT NULL,
    gate_id TEXT NOT NULL,
    decision TEXT NOT NULL,
    approver TEXT,
    rationale TEXT,
    expires_at TEXT,
    metadata_json TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_approval_subject_gate_created
ON approval_records(subject_id, gate_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_approval_gate_created
ON approval_records(gate_id, created_at DESC);
