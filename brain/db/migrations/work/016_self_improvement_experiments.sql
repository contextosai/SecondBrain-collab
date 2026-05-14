CREATE TABLE IF NOT EXISTS self_improvement_experiments (
    experiment_id TEXT PRIMARY KEY,
    cycle_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    status TEXT NOT NULL,
    verdict TEXT NOT NULL,
    lane TEXT NOT NULL,
    signal_type TEXT NOT NULL,
    domain TEXT NOT NULL,
    hypothesis TEXT NOT NULL,
    intervention_json TEXT NOT NULL DEFAULT '{}',
    source_evidence_json TEXT NOT NULL DEFAULT '{}',
    control_json TEXT NOT NULL DEFAULT '{}',
    trial_runs_json TEXT NOT NULL DEFAULT '[]',
    confirmation_runs_json TEXT NOT NULL DEFAULT '[]',
    metrics_json TEXT NOT NULL DEFAULT '{}',
    links_json TEXT NOT NULL DEFAULT '{}',
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_self_improvement_experiments_cycle
ON self_improvement_experiments(cycle_id, lane);

CREATE INDEX IF NOT EXISTS idx_self_improvement_experiments_lane_verdict
ON self_improvement_experiments(lane, verdict, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_self_improvement_experiments_signal
ON self_improvement_experiments(signal_type, updated_at DESC);
