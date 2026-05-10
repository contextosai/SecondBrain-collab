-- Migration 039: Decision Catalog v2
-- Adds Vedic-aligned first-class fields to decision_records:
--   intent_ref, context_snapshot_hash, strategy,
--   alternatives_considered, tags, regret_check

ALTER TABLE decision_records ADD COLUMN intent_ref TEXT NOT NULL DEFAULT '';
ALTER TABLE decision_records ADD COLUMN context_snapshot_hash TEXT NOT NULL DEFAULT '';
ALTER TABLE decision_records ADD COLUMN strategy TEXT NOT NULL DEFAULT '';
ALTER TABLE decision_records ADD COLUMN alternatives_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE decision_records ADD COLUMN tags_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE decision_records ADD COLUMN regret_check TEXT NOT NULL DEFAULT '';

CREATE INDEX IF NOT EXISTS idx_decision_records_intent ON decision_records(intent_ref);
CREATE INDEX IF NOT EXISTS idx_decision_records_strategy ON decision_records(strategy);
