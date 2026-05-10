-- Loyalty program tracking for travel toolset
CREATE TABLE IF NOT EXISTS loyalty_programs (
    program TEXT PRIMARY KEY,
    member_id TEXT,
    tier TEXT DEFAULT '',
    points INTEGER DEFAULT 0,
    updated_at TEXT DEFAULT (datetime('now'))
);
