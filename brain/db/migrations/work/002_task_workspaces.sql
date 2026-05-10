CREATE TABLE IF NOT EXISTS task_workspaces (
    workspace_id TEXT PRIMARY KEY,
    task_graph_id TEXT NOT NULL,
    goal TEXT NOT NULL DEFAULT '',
    workspace_path TEXT NOT NULL,
    artifact_root TEXT NOT NULL,
    base_ref TEXT NOT NULL DEFAULT '',
    branch TEXT,
    dry_run INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    permission_mode TEXT NOT NULL DEFAULT 'ask',
    sandbox_mode TEXT NOT NULL DEFAULT 'workspace-write',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    released_at TEXT,
    UNIQUE(task_graph_id, status)
);

CREATE INDEX IF NOT EXISTS idx_task_workspaces_task_graph
ON task_workspaces(task_graph_id, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_task_workspaces_status
ON task_workspaces(status, updated_at DESC);

CREATE TABLE IF NOT EXISTS task_workspace_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id TEXT NOT NULL,
    task_graph_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_task_workspace_events_workspace
ON task_workspace_events(workspace_id, created_at DESC);
