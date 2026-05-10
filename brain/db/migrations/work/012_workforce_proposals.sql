CREATE TABLE IF NOT EXISTS workforce_proposals (
    proposal_id TEXT PRIMARY KEY,
    workforce_id TEXT NOT NULL,
    run_id TEXT,
    role_id TEXT,
    project_id TEXT,
    kind TEXT NOT NULL DEFAULT 'task',
    title TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'proposed',
    target_type TEXT NOT NULL DEFAULT '',
    target_ref TEXT NOT NULL DEFAULT '',
    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_workforce_proposals_workforce
ON workforce_proposals(workforce_id, status, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_workforce_proposals_run
ON workforce_proposals(run_id, status, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_workforce_proposals_kind
ON workforce_proposals(kind, status, updated_at DESC);
