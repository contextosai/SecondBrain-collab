CREATE TABLE IF NOT EXISTS governed_actions (
    action_id TEXT PRIMARY KEY,
    action_type TEXT NOT NULL,
    title TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'drafted',
    requires_approval INTEGER NOT NULL DEFAULT 0,
    approval_gate TEXT,
    approval_status TEXT NOT NULL DEFAULT 'not_required',
    policy_level TEXT NOT NULL DEFAULT 'advisor',
    trace_id TEXT NOT NULL DEFAULT '',
    source_type TEXT NOT NULL DEFAULT '',
    source_ref TEXT NOT NULL DEFAULT '',
    result_ref TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    executed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_governed_actions_status ON governed_actions(status);
CREATE INDEX IF NOT EXISTS idx_governed_actions_type ON governed_actions(action_type);
CREATE INDEX IF NOT EXISTS idx_governed_actions_approval_status ON governed_actions(approval_status);
