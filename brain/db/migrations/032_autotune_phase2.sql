ALTER TABLE autotune_runs ADD COLUMN failure_class TEXT;
ALTER TABLE autotune_runs ADD COLUMN session_id TEXT;
ALTER TABLE autotune_runs ADD COLUMN idea_id TEXT;
ALTER TABLE autotune_runs ADD COLUMN pack TEXT;
ALTER TABLE autotune_runs ADD COLUMN worker_id TEXT;
ALTER TABLE autotune_runs ADD COLUMN worktree_path TEXT;
ALTER TABLE autotune_runs ADD COLUMN worktree_branch TEXT;
ALTER TABLE autotune_runs ADD COLUMN judge_summary_json TEXT;
ALTER TABLE autotune_runs ADD COLUMN change_summary_json TEXT;

ALTER TABLE autotune_lane_state ADD COLUMN promoted_run_id TEXT;
ALTER TABLE autotune_lane_state ADD COLUMN dependency_invalidated_at TEXT;
ALTER TABLE autotune_lane_state ADD COLUMN dependency_reason TEXT;

CREATE TABLE IF NOT EXISTS autotune_sessions (
    session_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    objective TEXT,
    lanes_json TEXT NOT NULL DEFAULT '[]',
    scheduler TEXT NOT NULL,
    max_duration_sec INTEGER NOT NULL,
    max_total_cost REAL,
    max_total_runs INTEGER NOT NULL,
    notes TEXT,
    status TEXT NOT NULL,
    summary TEXT,
    lane_budgets_json TEXT NOT NULL DEFAULT '{}',
    pack TEXT NOT NULL DEFAULT 'smoke',
    max_parallel INTEGER NOT NULL DEFAULT 1,
    pinned_lanes_json TEXT NOT NULL DEFAULT '[]',
    deprioritized_lanes_json TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS autotune_ideas (
    idea_id TEXT PRIMARY KEY,
    lane TEXT NOT NULL,
    created_at TEXT NOT NULL,
    source TEXT NOT NULL,
    title TEXT NOT NULL,
    hypothesis TEXT NOT NULL,
    expected_effect TEXT,
    mutation_strategy TEXT NOT NULL,
    target_files_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL,
    related_runs_json TEXT NOT NULL DEFAULT '[]',
    tags_json TEXT NOT NULL DEFAULT '[]',
    priority REAL NOT NULL DEFAULT 1.0
);

CREATE INDEX IF NOT EXISTS idx_autotune_ideas_lane_status
ON autotune_ideas (lane, status, created_at DESC);

CREATE TABLE IF NOT EXISTS autotune_benchmark_candidates (
    candidate_id TEXT PRIMARY KEY,
    lane TEXT NOT NULL,
    created_at TEXT NOT NULL,
    source TEXT NOT NULL,
    query TEXT NOT NULL,
    expected_outputs_json TEXT NOT NULL DEFAULT '[]',
    expected_refs_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    severity INTEGER NOT NULL DEFAULT 1,
    tags_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL,
    duplicate_of TEXT,
    dedupe_key TEXT,
    review_notes TEXT,
    run_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_autotune_benchmark_candidates_lane_status
ON autotune_benchmark_candidates (lane, status, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_autotune_benchmark_candidates_dedupe
ON autotune_benchmark_candidates (lane, dedupe_key);

CREATE TABLE IF NOT EXISTS autotune_benchmark_cases (
    case_id TEXT PRIMARY KEY,
    lane TEXT NOT NULL,
    pack TEXT NOT NULL,
    source TEXT NOT NULL,
    query TEXT NOT NULL,
    expected_outputs_json TEXT NOT NULL DEFAULT '[]',
    expected_refs_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    severity INTEGER NOT NULL DEFAULT 1,
    tags_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    promoted_at TEXT,
    active INTEGER NOT NULL DEFAULT 1
);

CREATE INDEX IF NOT EXISTS idx_autotune_benchmark_cases_lane_pack
ON autotune_benchmark_cases (lane, pack, active);

CREATE TABLE IF NOT EXISTS autotune_judge_results (
    run_id TEXT NOT NULL,
    lane TEXT NOT NULL,
    judge TEXT NOT NULL,
    status TEXT NOT NULL,
    score REAL NOT NULL DEFAULT 0,
    confidence REAL NOT NULL DEFAULT 1.0,
    explanation TEXT NOT NULL DEFAULT '',
    details_json TEXT NOT NULL DEFAULT '{}',
    required INTEGER NOT NULL DEFAULT 0,
    weight REAL NOT NULL DEFAULT 1.0
);

CREATE INDEX IF NOT EXISTS idx_autotune_judge_results_run
ON autotune_judge_results (run_id);

CREATE TABLE IF NOT EXISTS autotune_promotion_bundles (
    promotion_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    lane TEXT NOT NULL,
    session_id TEXT,
    run_id TEXT NOT NULL,
    best_commit TEXT NOT NULL,
    parent_commit TEXT NOT NULL,
    metrics_before_json TEXT NOT NULL DEFAULT '{}',
    metrics_after_json TEXT NOT NULL DEFAULT '{}',
    benchmark_results_json TEXT NOT NULL DEFAULT '{}',
    judge_summary_json TEXT NOT NULL DEFAULT '{}',
    risk_notes_json TEXT NOT NULL DEFAULT '[]',
    impacted_lanes_json TEXT NOT NULL DEFAULT '[]',
    diff_summary_json TEXT NOT NULL DEFAULT '[]',
    reproduction_commands_json TEXT NOT NULL DEFAULT '[]',
    checklist_json TEXT NOT NULL DEFAULT '[]',
    artifact_path TEXT
);

CREATE INDEX IF NOT EXISTS idx_autotune_promotion_lane_created
ON autotune_promotion_bundles (lane, created_at DESC);

CREATE TABLE IF NOT EXISTS autotune_lane_health (
    lane TEXT PRIMARY KEY,
    updated_at TEXT NOT NULL,
    status TEXT NOT NULL,
    failure_streak INTEGER NOT NULL DEFAULT 0,
    recent_failure_rate REAL NOT NULL DEFAULT 0,
    active_runs INTEGER NOT NULL DEFAULT 0,
    active_worktrees INTEGER NOT NULL DEFAULT 0,
    total_runs INTEGER NOT NULL DEFAULT 0,
    total_failures INTEGER NOT NULL DEFAULT 0,
    last_failure_class TEXT,
    paused_until TEXT,
    notes_json TEXT NOT NULL DEFAULT '[]',
    invalidated_by_json TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS autotune_worktree_leases (
    lease_id TEXT PRIMARY KEY,
    lane TEXT NOT NULL,
    run_id TEXT NOT NULL,
    session_id TEXT,
    created_at TEXT NOT NULL,
    released_at TEXT,
    status TEXT NOT NULL,
    parent_commit TEXT NOT NULL,
    branch TEXT,
    worktree_path TEXT,
    dry_run INTEGER NOT NULL DEFAULT 0,
    worker_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_autotune_worktree_leases_status
ON autotune_worktree_leases (status, lane, created_at DESC);
