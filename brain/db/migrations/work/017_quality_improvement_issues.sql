CREATE TABLE IF NOT EXISTS quality_improvement_issues (
    issue_id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    severity TEXT NOT NULL DEFAULT 'medium',
    recurrence_count INTEGER NOT NULL DEFAULT 1,
    route TEXT,
    lane TEXT,
    target_suite TEXT NOT NULL DEFAULT 'internal_replay',
    failure_signatures_json TEXT NOT NULL DEFAULT '[]',
    source_quality_run_ids_json TEXT NOT NULL DEFAULT '[]',
    replay_case_ids_json TEXT NOT NULL DEFAULT '[]',
    trace_ids_json TEXT NOT NULL DEFAULT '[]',
    session_ids_json TEXT NOT NULL DEFAULT '[]',
    issue_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_quality_improvement_issues_status
ON quality_improvement_issues(status, severity, recurrence_count DESC, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_quality_improvement_issues_route_lane
ON quality_improvement_issues(route, lane);

CREATE INDEX IF NOT EXISTS idx_quality_improvement_issues_target_suite
ON quality_improvement_issues(target_suite, status);
