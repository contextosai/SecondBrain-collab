-- Initial schema migration
-- Creates core tables for SecondBrain event logging

CREATE TABLE IF NOT EXISTS ingests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    path TEXT NOT NULL,
    doc_type TEXT NOT NULL,
    chunk_count INTEGER NOT NULL,
    metadata TEXT
);

CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    action_type TEXT NOT NULL,
    description TEXT NOT NULL,
    input_data TEXT,
    output_data TEXT,
    status TEXT NOT NULL DEFAULT 'completed'
);

CREATE TABLE IF NOT EXISTS answers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    sources TEXT,
    context_pack TEXT
);

CREATE INDEX IF NOT EXISTS idx_ingests_timestamp ON ingests(timestamp);
CREATE INDEX IF NOT EXISTS idx_actions_timestamp ON actions(timestamp);
CREATE INDEX IF NOT EXISTS idx_answers_timestamp ON answers(timestamp);
CREATE INDEX IF NOT EXISTS idx_ingests_path ON ingests(path);
