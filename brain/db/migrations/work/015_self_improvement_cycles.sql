CREATE TABLE IF NOT EXISTS self_improvement_cycles (
    cycle_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    dry_run INTEGER NOT NULL DEFAULT 0,
    targets_found INTEGER NOT NULL DEFAULT 0,
    ideas_seeded INTEGER NOT NULL DEFAULT 0,
    goals_registered_json TEXT NOT NULL DEFAULT '[]',
    runs_executed_json TEXT NOT NULL DEFAULT '[]',
    targets_json TEXT NOT NULL DEFAULT '[]',
    source_episode_ids_json TEXT NOT NULL DEFAULT '[]',
    errors_json TEXT NOT NULL DEFAULT '[]',
    result_json TEXT NOT NULL DEFAULT '{}',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_self_improvement_cycles_started
ON self_improvement_cycles(started_at DESC);

CREATE INDEX IF NOT EXISTS idx_self_improvement_cycles_status
ON self_improvement_cycles(status, started_at DESC);
