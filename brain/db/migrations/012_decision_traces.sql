-- Decision trace store for replayable orchestration artifacts

CREATE TABLE IF NOT EXISTS decision_traces (
    trace_id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL,
    session_id TEXT,
    correlation_id TEXT,
    task_graph_id TEXT NOT NULL,
    goal TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    policy_manifest_json TEXT NOT NULL DEFAULT '[]',
    tool_manifest_json TEXT NOT NULL DEFAULT '[]',
    evidence_manifest_json TEXT NOT NULL DEFAULT '[]',
    decision_log_json TEXT NOT NULL DEFAULT '[]',
    tool_calls_json TEXT NOT NULL DEFAULT '[]',
    step_results_json TEXT NOT NULL DEFAULT '[]',
    error_json TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_decision_traces_task_graph
ON decision_traces(task_graph_id);

CREATE INDEX IF NOT EXISTS idx_decision_traces_session
ON decision_traces(session_id);

CREATE INDEX IF NOT EXISTS idx_decision_traces_status
ON decision_traces(status);

CREATE INDEX IF NOT EXISTS idx_decision_traces_started
ON decision_traces(started_at DESC);
