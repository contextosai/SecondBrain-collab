CREATE TABLE IF NOT EXISTS runtime_event_records (
    event_record_id TEXT PRIMARY KEY,
    source_event_id INTEGER,
    event_type TEXT NOT NULL,
    surface TEXT NOT NULL,
    session_id TEXT,
    turn_id TEXT,
    trace_id TEXT,
    status TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_runtime_event_records_session
ON runtime_event_records(session_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_runtime_event_records_trace
ON runtime_event_records(trace_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_runtime_event_records_type
ON runtime_event_records(event_type, created_at DESC);

CREATE TABLE IF NOT EXISTS context_provenance_records (
    provenance_id TEXT PRIMARY KEY,
    session_id TEXT,
    turn_id TEXT,
    context_pack_id TEXT,
    source_uri TEXT NOT NULL,
    source_path TEXT NOT NULL DEFAULT '',
    source_type TEXT NOT NULL DEFAULT '',
    anchor TEXT NOT NULL DEFAULT '',
    score REAL NOT NULL DEFAULT 0.0,
    retrieval_mode TEXT NOT NULL DEFAULT '',
    promotion_state TEXT NOT NULL DEFAULT '',
    memory_category TEXT,
    citation_anchor TEXT,
    source_hash TEXT,
    freshness_status TEXT NOT NULL DEFAULT 'unknown',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_context_provenance_session
ON context_provenance_records(session_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_context_provenance_source
ON context_provenance_records(source_uri, source_hash);

CREATE TABLE IF NOT EXISTS provider_route_decisions (
    route_id TEXT PRIMARY KEY,
    session_id TEXT,
    turn_id TEXT,
    requested_provider TEXT NOT NULL DEFAULT '',
    requested_model TEXT NOT NULL DEFAULT '',
    actual_provider TEXT NOT NULL DEFAULT '',
    actual_model TEXT NOT NULL DEFAULT '',
    fallback_count INTEGER NOT NULL DEFAULT 0,
    failures_json TEXT NOT NULL DEFAULT '[]',
    cost_usd REAL NOT NULL DEFAULT 0.0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_provider_route_decisions_session
ON provider_route_decisions(session_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_provider_route_decisions_actual
ON provider_route_decisions(actual_provider, actual_model, created_at DESC);

CREATE TABLE IF NOT EXISTS policy_simulation_runs (
    simulation_id TEXT PRIMARY KEY,
    input_kind TEXT NOT NULL,
    action_class TEXT NOT NULL DEFAULT '',
    approval_mode TEXT NOT NULL DEFAULT '',
    decision TEXT NOT NULL DEFAULT '',
    approval_required INTEGER NOT NULL DEFAULT 0,
    reasons_json TEXT NOT NULL DEFAULT '[]',
    matched_patterns_json TEXT NOT NULL DEFAULT '[]',
    input_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_policy_simulation_runs_kind
ON policy_simulation_runs(input_kind, created_at DESC);

CREATE TABLE IF NOT EXISTS approval_decision_ledger (
    ledger_id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL,
    source_surface TEXT NOT NULL DEFAULT '',
    action_pattern TEXT NOT NULL DEFAULT '',
    action_class TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    decision TEXT NOT NULL DEFAULT '',
    rationale TEXT,
    session_id TEXT,
    run_id TEXT,
    trace_id TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    resolved_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_approval_decision_ledger_request
ON approval_decision_ledger(request_id);

CREATE INDEX IF NOT EXISTS idx_approval_decision_ledger_session
ON approval_decision_ledger(session_id, created_at DESC);
