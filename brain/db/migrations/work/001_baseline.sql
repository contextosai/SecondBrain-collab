CREATE TABLE IF NOT EXISTS action_cache (
    cache_key TEXT PRIMARY KEY,
    capability TEXT NOT NULL,
    args_hash TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT
);

CREATE TABLE IF NOT EXISTS agent_manifests (
    id TEXT PRIMARY KEY,
    slug TEXT NOT NULL,
    name TEXT NOT NULL,
    version TEXT NOT NULL DEFAULT '0.1.0',
    description TEXT NOT NULL DEFAULT '',
    author TEXT,
    entrypoint TEXT NOT NULL DEFAULT 'template_runtime',
    manifest_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_capabilities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL REFERENCES agent_manifests(id) ON DELETE CASCADE,
    -- Capability kind values include intent, tag, domain, pattern, modality, safety_profile.
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    UNIQUE(agent_id, kind, value)
);

CREATE TABLE IF NOT EXISTS agent_prompt_packs (
    pack_id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agent_manifests(id) ON DELETE CASCADE,
    version TEXT NOT NULL DEFAULT '0.1.0',
    pack_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_subagents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    parent_agent_id TEXT NOT NULL REFERENCES agent_manifests(id) ON DELETE CASCADE,
    child_agent_id TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT '',
    when_to_call TEXT NOT NULL DEFAULT '',
    UNIQUE(parent_agent_id, child_agent_id)
);

CREATE TABLE IF NOT EXISTS agent_tasks (
    task_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    priority TEXT NOT NULL DEFAULT 'medium',
    labels_json TEXT NOT NULL DEFAULT '[]',
    due_at TEXT,
    parent_id TEXT,
    blockers_json TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT 'agent',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    owner TEXT NOT NULL DEFAULT '',
    owner_person_id TEXT
);

CREATE TABLE IF NOT EXISTS agent_tools (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL REFERENCES agent_manifests(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    server_name TEXT,
    tool_name TEXT,
    details_json TEXT
);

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

CREATE TABLE IF NOT EXISTS autotune_confirmation_attempts (
    attempt_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    lane TEXT NOT NULL,
    mode TEXT NOT NULL,
    pack TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    primary_metric_value REAL,
    guard_metrics_json TEXT NOT NULL DEFAULT '{}',
    judge_summary_json TEXT,
    reason TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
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

CREATE TABLE IF NOT EXISTS autotune_lane_state (
    lane TEXT PRIMARY KEY,
    baseline_primary_value REAL,
    best_primary_value REAL,
    best_run_id TEXT,
    accepted_commit TEXT,
    accepted_branch TEXT,
    last_run_id TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    promoted_run_id TEXT,
    dependency_invalidated_at TEXT,
    dependency_reason TEXT
);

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

CREATE TABLE IF NOT EXISTS autotune_runs (
    run_id TEXT PRIMARY KEY,
    lane TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    parent_commit TEXT NOT NULL,
    candidate_commit TEXT NOT NULL,
    candidate_branch TEXT,
    primary_metric_name TEXT NOT NULL,
    primary_metric_value REAL,
    guard_metrics_json TEXT NOT NULL DEFAULT '{}',
    idea_summary TEXT NOT NULL,
    diff_summary_json TEXT NOT NULL DEFAULT '[]',
    diff_text TEXT,
    files_touched_json TEXT NOT NULL DEFAULT '[]',
    lines_added INTEGER NOT NULL DEFAULT 0,
    lines_removed INTEGER NOT NULL DEFAULT 0,
    token_usage INTEGER,
    model TEXT,
    duration_sec REAL NOT NULL DEFAULT 0,
    failure_reason TEXT,
    baseline_primary_value REAL,
    raw_primary_gain REAL,
    effective_primary_gain REAL,
    complexity_penalty REAL,
    artifact_path TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    failure_class TEXT,
    session_id TEXT,
    idea_id TEXT,
    pack TEXT,
    worker_id TEXT,
    worktree_path TEXT,
    worktree_branch TEXT,
    judge_summary_json TEXT,
    change_summary_json TEXT,
    confirmation_result_json TEXT,
    trace_id TEXT,
    blocked_stage TEXT,
    blocked_reason TEXT,
    cognitive_summary_json TEXT
);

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

CREATE TABLE IF NOT EXISTS eval_cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    eval_run_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    status TEXT NOT NULL,
    expected_json TEXT,
    actual_json TEXT,
    metrics_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS eval_failures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    eval_run_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS eval_runs (
    eval_run_id TEXT PRIMARY KEY,
    suite TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    summary_json TEXT NOT NULL DEFAULT '{}'
);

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

CREATE TABLE IF NOT EXISTS project_dependencies (
    from_id TEXT NOT NULL,
    to_id TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (from_id, to_id)
);

CREATE TABLE IF NOT EXISTS projects (
    project_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT DEFAULT '',
    status TEXT DEFAULT 'active',
    priority TEXT DEFAULT 'medium',
    deadline TEXT,
    goals_json TEXT DEFAULT '[]',
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS project_milestones (
    milestone_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    title TEXT NOT NULL,
    status TEXT DEFAULT 'pending',
    due_date TEXT,
    completed_at TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS reports (
    report_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    query TEXT DEFAULT '',
    output_path TEXT DEFAULT '',
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS scheduled_tasks (
    task_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT DEFAULT '',
    status TEXT DEFAULT 'pending',
    priority TEXT DEFAULT 'medium',
    due_date TEXT,
    recurrence TEXT,
    project_id TEXT REFERENCES projects(project_id),
    created_at TEXT DEFAULT (datetime('now')),
    owner TEXT NOT NULL DEFAULT '',
    owner_person_id TEXT
);

CREATE TABLE IF NOT EXISTS skill_registry (
    name TEXT PRIMARY KEY,
    description TEXT NOT NULL DEFAULT '',
    version TEXT NOT NULL DEFAULT '0.1.0',
    content_hash TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS task_graphs (
    task_graph_id TEXT PRIMARY KEY,
    goal TEXT NOT NULL,
    risk_level TEXT NOT NULL,
    status TEXT NOT NULL,
    metadata_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_graph_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT,
    dependencies_json TEXT,
    tool_requirements_json TEXT,
    write_action INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    output_json TEXT,
    FOREIGN KEY(task_graph_id) REFERENCES task_graphs(task_graph_id)
);

CREATE TABLE IF NOT EXISTS workflows (
    id TEXT PRIMARY KEY,
    version TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    source_path TEXT NOT NULL,
    parsed_json TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS workflow_runs (
    run_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    workflow_version TEXT NOT NULL,
    inputs_json TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    trace_id TEXT
);

CREATE TABLE IF NOT EXISTS workflow_run_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS improvement_batches (
    batch_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,
    real_session_limit INTEGER NOT NULL DEFAULT 25,
    recent_event_limit INTEGER NOT NULL DEFAULT 50,
    synthetic_guards_json TEXT NOT NULL DEFAULT '[]',
    synthetic_pack TEXT NOT NULL DEFAULT 'smoke',
    notes TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS improvement_cases (
    improvement_case_id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    source_candidate_id TEXT,
    synthetic_suite_name TEXT,
    synthetic_case_id TEXT,
    guard_only INTEGER NOT NULL DEFAULT 0,
    route TEXT NOT NULL,
    route_reason TEXT NOT NULL,
    route_confidence REAL NOT NULL DEFAULT 1.0,
    priority_score REAL NOT NULL DEFAULT 0,
    auto_runnable INTEGER NOT NULL DEFAULT 0,
    lane TEXT,
    query TEXT NOT NULL,
    severity INTEGER NOT NULL DEFAULT 1,
    failure_type TEXT,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    tags_json TEXT NOT NULL DEFAULT '[]',
    replay_artifact_path TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS improvement_decisions (
    decision_id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    improvement_case_id TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    decision TEXT NOT NULL,
    decided_by TEXT NOT NULL DEFAULT 'manual',
    notes TEXT
);

CREATE TABLE IF NOT EXISTS improvement_runs (
    run_id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    artifacts_dir TEXT NOT NULL,
    intake_path TEXT NOT NULL,
    report_json TEXT NOT NULL,
    artifact_path TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);
