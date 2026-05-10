CREATE TABLE IF NOT EXISTS mcp_approval_memory (
    memory_id TEXT PRIMARY KEY,
    server_id TEXT NOT NULL,
    capability_name TEXT NOT NULL DEFAULT '',
    decision TEXT NOT NULL,
    scope TEXT NOT NULL,
    session_id TEXT,
    profile TEXT,
    workspace_id TEXT,
    transport TEXT NOT NULL,
    trust_tier TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT 'user',
    rationale TEXT,
    side_effect_class TEXT,
    input_constraint_json TEXT,
    action_fingerprint TEXT NOT NULL,
    safety_fingerprint TEXT NOT NULL,
    metadata_json TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT,
    revoked_at TEXT,
    revoked_reason TEXT,
    last_used_at TEXT,
    use_count INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_mcp_approval_memory_lookup
ON mcp_approval_memory(server_id, capability_name, decision, scope);

CREATE INDEX IF NOT EXISTS idx_mcp_approval_memory_active
ON mcp_approval_memory(revoked_at, expires_at, created_at);

CREATE TABLE IF NOT EXISTS mcp_governance_overrides (
    override_id TEXT PRIMARY KEY,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    action TEXT NOT NULL,
    value_json TEXT,
    rationale TEXT,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT 'operator',
    revoked_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_mcp_governance_target
ON mcp_governance_overrides(target_type, target_id, action, revoked_at);

CREATE TABLE IF NOT EXISTS mcp_eval_runs (
    eval_run_id TEXT PRIMARY KEY,
    suite TEXT NOT NULL,
    scenario_name TEXT NOT NULL,
    status TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_mcp_eval_runs_suite
ON mcp_eval_runs(suite, created_at);

CREATE TABLE IF NOT EXISTS mcp_eval_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    eval_run_id TEXT NOT NULL,
    variant TEXT NOT NULL,
    metrics_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_mcp_eval_results_run
ON mcp_eval_results(eval_run_id, variant);
