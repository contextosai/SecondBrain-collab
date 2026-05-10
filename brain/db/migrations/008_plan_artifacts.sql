-- Plan artifacts with explicit approval/execution lifecycle

CREATE TABLE IF NOT EXISTS plan_artifacts (
    plan_id TEXT PRIMARY KEY,
    task_graph_id TEXT NOT NULL UNIQUE,
    goal TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'planned',
    permission_mode TEXT NOT NULL DEFAULT 'ask',
    metadata_json TEXT,
    created_at TEXT NOT NULL,
    approved_at TEXT,
    executed_at TEXT,
    FOREIGN KEY(task_graph_id) REFERENCES task_graphs(task_graph_id)
);

CREATE INDEX IF NOT EXISTS idx_plan_artifacts_status ON plan_artifacts(status);
CREATE INDEX IF NOT EXISTS idx_plan_artifacts_created_at ON plan_artifacts(created_at);
