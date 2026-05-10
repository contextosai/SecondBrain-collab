CREATE TABLE IF NOT EXISTS quality_run_summaries (
    quality_run_id TEXT PRIMARY KEY,
    trace_id TEXT,
    session_id TEXT,
    run_id TEXT,
    batch_id TEXT,
    suite_id TEXT,
    route TEXT,
    lane TEXT,
    task_family TEXT,
    source_kind TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'unknown',
    overall_score REAL NOT NULL DEFAULT 0.0,
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    summary_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_quality_run_summaries_updated_at
ON quality_run_summaries(updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_quality_run_summaries_trace
ON quality_run_summaries(trace_id);

CREATE INDEX IF NOT EXISTS idx_quality_run_summaries_session
ON quality_run_summaries(session_id);

CREATE INDEX IF NOT EXISTS idx_quality_run_summaries_route_lane
ON quality_run_summaries(route, lane);

CREATE TABLE IF NOT EXISTS quality_suite_summaries (
    suite_id TEXT PRIMARY KEY,
    family TEXT NOT NULL DEFAULT '',
    suite_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'unknown',
    total INTEGER NOT NULL DEFAULT 0,
    passed INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    avg_score REAL NOT NULL DEFAULT 0.0,
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    summary_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_quality_suite_summaries_family
ON quality_suite_summaries(family, updated_at DESC);

CREATE TABLE IF NOT EXISTS quality_gate_decisions (
    gate_id TEXT PRIMARY KEY,
    scope TEXT NOT NULL DEFAULT 'global',
    scope_key TEXT NOT NULL DEFAULT 'latest',
    gate TEXT NOT NULL DEFAULT 'HITL',
    relevant_surface TEXT NOT NULL DEFAULT 'all',
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    reasons_json TEXT NOT NULL DEFAULT '[]',
    metrics_json TEXT NOT NULL DEFAULT '{}',
    decision_json TEXT NOT NULL DEFAULT '{}'
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_quality_gate_decisions_scope
ON quality_gate_decisions(scope, scope_key, relevant_surface);
