-- Runtime decision records for the Decision Catalog layer.
CREATE TABLE IF NOT EXISTS decision_records (
    record_id TEXT PRIMARY KEY,
    decision_key TEXT NOT NULL,
    decision_version TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'DECIDED',
    subject_ids_json TEXT NOT NULL DEFAULT '[]',
    inputs_refs_json TEXT NOT NULL DEFAULT '{}',
    output_json TEXT NOT NULL DEFAULT '{}',
    confidence REAL NOT NULL DEFAULT 1.0,
    rationale_json TEXT NOT NULL DEFAULT '{}',
    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
    policy_result_json TEXT NOT NULL DEFAULT '{}',
    budget_usage_json TEXT NOT NULL DEFAULT '{}',
    lineage_json TEXT NOT NULL DEFAULT '{}',
    metadata_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_dr_key ON decision_records(decision_key);
CREATE INDEX IF NOT EXISTS idx_dr_ts ON decision_records(timestamp);
CREATE INDEX IF NOT EXISTS idx_dr_status ON decision_records(status);
