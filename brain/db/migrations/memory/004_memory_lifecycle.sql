-- Migration 046: Memory lifecycle fields
-- Adds static/dynamic tier, soft-delete, temporal expiry, and version chain
-- to long_term_memories.

ALTER TABLE long_term_memories ADD COLUMN is_static    INTEGER NOT NULL DEFAULT 0;
ALTER TABLE long_term_memories ADD COLUMN is_forgotten INTEGER NOT NULL DEFAULT 0;
ALTER TABLE long_term_memories ADD COLUMN forget_after  TEXT;
ALTER TABLE long_term_memories ADD COLUMN forget_reason TEXT;
ALTER TABLE long_term_memories ADD COLUMN parent_memory_id TEXT;
ALTER TABLE long_term_memories ADD COLUMN root_memory_id   TEXT;
ALTER TABLE long_term_memories ADD COLUMN is_latest    INTEGER NOT NULL DEFAULT 1;

-- Index: fast lookup of non-forgotten, non-expired active memories
CREATE INDEX IF NOT EXISTS idx_ltm_lifecycle
    ON long_term_memories (is_forgotten, is_latest, forget_after);

-- Index: version chain traversal (all versions of a root)
CREATE INDEX IF NOT EXISTS idx_ltm_root
    ON long_term_memories (root_memory_id)
    WHERE root_memory_id IS NOT NULL;
