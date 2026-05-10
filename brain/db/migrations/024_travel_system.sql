-- Cognitive travel system: goal-driven planning, simulation, and monitoring.

CREATE TABLE IF NOT EXISTS travel_goals (
    goal_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL DEFAULT 'default',
    goal_type TEXT NOT NULL DEFAULT 'trip',         -- trip|flight|hotel|activity
    status TEXT NOT NULL DEFAULT 'planning',        -- planning|searching|optimizing|confirming|booked|monitoring|completed|cancelled
    destination TEXT NOT NULL,
    origin TEXT NOT NULL DEFAULT '',
    date_start TEXT NOT NULL DEFAULT '',
    date_end TEXT NOT NULL DEFAULT '',
    budget_amount REAL NOT NULL DEFAULT 0.0,
    budget_currency TEXT NOT NULL DEFAULT 'INR',
    preferences_json TEXT NOT NULL DEFAULT '{}',
    risk_profile_json TEXT NOT NULL DEFAULT '{}',
    constraints_json TEXT NOT NULL DEFAULT '{}',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_travel_goals_status ON travel_goals(status);
CREATE INDEX IF NOT EXISTS idx_travel_goals_user_created ON travel_goals(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_travel_goals_dates ON travel_goals(date_start, date_end);

CREATE TABLE IF NOT EXISTS travel_events (
    event_id TEXT PRIMARY KEY,
    goal_id TEXT NOT NULL REFERENCES travel_goals(goal_id),
    user_id TEXT NOT NULL DEFAULT 'default',
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_travel_events_goal_created ON travel_events(goal_id, created_at);
CREATE INDEX IF NOT EXISTS idx_travel_events_type ON travel_events(event_type);

CREATE TABLE IF NOT EXISTS travel_preferences (
    pref_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL DEFAULT 'default',
    category TEXT NOT NULL DEFAULT 'general',       -- flight|hotel|dining|activity|general
    key TEXT NOT NULL,
    value TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0.5,
    source_type TEXT NOT NULL DEFAULT 'stated',     -- stated|inferred|learned
    source_goal_ids_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_used_at TEXT NOT NULL DEFAULT '',
    UNIQUE(user_id, category, key)
);

CREATE TABLE IF NOT EXISTS travel_plans (
    plan_id TEXT PRIMARY KEY,
    goal_id TEXT NOT NULL REFERENCES travel_goals(goal_id),
    plan_version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'candidate',       -- candidate|simulated|recommended|selected|booked
    total_cost REAL NOT NULL DEFAULT 0.0,
    currency TEXT NOT NULL DEFAULT 'INR',
    components_json TEXT NOT NULL DEFAULT '[]',
    scores_json TEXT NOT NULL DEFAULT '{}',
    risks_json TEXT NOT NULL DEFAULT '{}',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_travel_plans_goal ON travel_plans(goal_id);
CREATE INDEX IF NOT EXISTS idx_travel_plans_status ON travel_plans(status);
