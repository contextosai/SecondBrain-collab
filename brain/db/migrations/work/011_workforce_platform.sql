CREATE TABLE IF NOT EXISTS workforce_specs (
    workforce_id TEXT PRIMARY KEY,
    version TEXT NOT NULL,
    sha256 TEXT NOT NULL DEFAULT '',
    source_path TEXT NOT NULL DEFAULT '',
    parsed_json TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_workforce_specs_enabled
ON workforce_specs(enabled, updated_at DESC);

CREATE TABLE IF NOT EXISTS workforce_project_bindings (
    workforce_id TEXT NOT NULL,
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    status TEXT NOT NULL DEFAULT 'active',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (workforce_id, project_id)
);

CREATE INDEX IF NOT EXISTS idx_workforce_project_bindings_project
ON workforce_project_bindings(project_id, status, updated_at DESC);

CREATE TABLE IF NOT EXISTS workforce_runs (
    run_id TEXT PRIMARY KEY,
    workforce_id TEXT NOT NULL,
    workforce_version TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    dashboard_uri TEXT NOT NULL DEFAULT '',
    selected_project_ids_json TEXT NOT NULL DEFAULT '[]',
    error TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_workforce_runs_workforce
ON workforce_runs(workforce_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_workforce_runs_status
ON workforce_runs(status, updated_at DESC);

CREATE TABLE IF NOT EXISTS workforce_role_runs (
    role_run_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES workforce_runs(run_id),
    workforce_id TEXT NOT NULL,
    role_id TEXT NOT NULL,
    project_id TEXT,
    session_id TEXT,
    status TEXT NOT NULL,
    artifact_uri TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_workforce_role_runs_run
ON workforce_role_runs(run_id, created_at ASC);

CREATE INDEX IF NOT EXISTS idx_workforce_role_runs_session
ON workforce_role_runs(session_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS workforce_lessons (
    lesson_id TEXT PRIMARY KEY,
    workforce_id TEXT NOT NULL,
    run_id TEXT,
    project_id TEXT,
    title TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'proposed',
    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    promoted_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_workforce_lessons_workforce
ON workforce_lessons(workforce_id, status, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_workforce_lessons_project
ON workforce_lessons(project_id, status, updated_at DESC);
