-- Procedural-memory governance metadata for SKILL.md registry rows.
ALTER TABLE skill_registry ADD COLUMN trust_level TEXT NOT NULL DEFAULT 'local';
ALTER TABLE skill_registry ADD COLUMN safety_class TEXT NOT NULL DEFAULT 'standard';
ALTER TABLE skill_registry ADD COLUMN required_tools_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE skill_registry ADD COLUMN examples_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE skill_registry ADD COLUMN tests_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE skill_registry ADD COLUMN performance_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE skill_registry ADD COLUMN metadata_json TEXT NOT NULL DEFAULT '{}';

CREATE INDEX IF NOT EXISTS idx_skill_registry_trust ON skill_registry (trust_level);
CREATE INDEX IF NOT EXISTS idx_skill_registry_safety ON skill_registry (safety_class);
