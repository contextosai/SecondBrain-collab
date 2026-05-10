-- Project inter-dependency tracking
CREATE TABLE IF NOT EXISTS project_dependencies (
    from_id TEXT NOT NULL,
    to_id TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (from_id, to_id)
);

CREATE INDEX IF NOT EXISTS idx_proj_deps_from ON project_dependencies(from_id);
CREATE INDEX IF NOT EXISTS idx_proj_deps_to ON project_dependencies(to_id);
