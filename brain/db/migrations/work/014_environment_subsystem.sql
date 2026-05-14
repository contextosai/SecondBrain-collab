CREATE TABLE IF NOT EXISTS environment_episodes (
    episode_id TEXT PRIMARY KEY,
    env_id TEXT NOT NULL,
    task_id TEXT,
    task_json TEXT NOT NULL DEFAULT '{}',
    initial_observation_json TEXT NOT NULL DEFAULT '{}',
    final_state_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'running',
    total_reward REAL NOT NULL DEFAULT 0.0,
    normalized_reward REAL NOT NULL DEFAULT 0.0,
    steps_count INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_environment_episodes_env_status
ON environment_episodes(env_id, status, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_environment_episodes_task
ON environment_episodes(task_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS environment_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    episode_id TEXT NOT NULL,
    step_index INTEGER NOT NULL,
    action_json TEXT NOT NULL,
    observation_json TEXT NOT NULL,
    reward_json TEXT NOT NULL DEFAULT '{}',
    terminated INTEGER NOT NULL DEFAULT 0,
    truncated INTEGER NOT NULL DEFAULT 0,
    terminal_reason TEXT,
    info_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(episode_id) REFERENCES environment_episodes(episode_id) ON DELETE CASCADE,
    UNIQUE(episode_id, step_index)
);

CREATE INDEX IF NOT EXISTS idx_environment_steps_episode
ON environment_steps(episode_id, step_index ASC);
