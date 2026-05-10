CREATE TABLE IF NOT EXISTS memory_review_queue (
    proposal_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    owner_role TEXT NOT NULL,
    decision_right TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending_review',
    items_json TEXT NOT NULL DEFAULT '[]',
    source_trace_id TEXT,
    source_run_id TEXT,
    protocol_id TEXT,
    surface TEXT,
    reviewer TEXT,
    rationale TEXT,
    approval_id TEXT,
    applied_memory_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    reviewed_at TEXT,
    applied_at TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_memory_review_queue_status
ON memory_review_queue(status, created_at DESC);
