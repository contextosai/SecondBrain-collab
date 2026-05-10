CREATE TABLE IF NOT EXISTS quality_replay_evidence_links (
    link_id TEXT PRIMARY KEY,
    replay_case_id TEXT NOT NULL,
    source_quality_run_id TEXT NOT NULL,
    trace_id TEXT,
    session_id TEXT,
    failure_signatures_json TEXT NOT NULL DEFAULT '[]',
    eval_run_id TEXT,
    promotion_state TEXT NOT NULL DEFAULT 'proposed',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_quality_replay_evidence_case
ON quality_replay_evidence_links(replay_case_id);

CREATE INDEX IF NOT EXISTS idx_quality_replay_evidence_source
ON quality_replay_evidence_links(source_quality_run_id);
