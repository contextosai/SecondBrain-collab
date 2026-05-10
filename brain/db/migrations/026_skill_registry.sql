-- Skill registry table for persisting SKILL.md metadata
CREATE TABLE IF NOT EXISTS skill_registry (
    name        TEXT    PRIMARY KEY,
    description TEXT    NOT NULL DEFAULT '',
    version     TEXT    NOT NULL DEFAULT '0.1.0',
    content_hash TEXT   NOT NULL DEFAULT '',
    path        TEXT    NOT NULL DEFAULT '',
    trust_level TEXT    NOT NULL DEFAULT 'local',
    safety_class TEXT   NOT NULL DEFAULT 'standard',
    required_tools_json TEXT NOT NULL DEFAULT '[]',
    examples_json TEXT NOT NULL DEFAULT '[]',
    tests_json TEXT NOT NULL DEFAULT '[]',
    performance_json TEXT NOT NULL DEFAULT '{}',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    updated_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_skill_registry_updated ON skill_registry (updated_at);
CREATE INDEX IF NOT EXISTS idx_skill_registry_trust ON skill_registry (trust_level);
CREATE INDEX IF NOT EXISTS idx_skill_registry_safety ON skill_registry (safety_class);
