-- Migration 007: Memory reorganization proposals.
--
-- Mirrors Anthropic Dreams' defining semantic: a rebuild cycle writes a
-- single "proposal" describing a set of mutations against the live LTM
-- (merge, supersede, deprecate). The live store is not touched until a
-- human runs `sb brain reorganize accept <id>`, which applies the
-- proposal's mutations in a single transaction.
--
-- We store the full structured proposal as JSON so the application code
-- owns its shape; the table only carries enough columns to filter and
-- audit pending vs accepted vs rejected rows.

CREATE TABLE IF NOT EXISTS memory_reorg_proposals (
    proposal_id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'pending',     -- pending|accepted|rejected
    method TEXT NOT NULL DEFAULT 'heuristic',   -- heuristic|llm
    instructions TEXT NOT NULL DEFAULT '',
    lookback_days INTEGER NOT NULL DEFAULT 0,
    mutation_count INTEGER NOT NULL DEFAULT 0,
    proposal_json TEXT NOT NULL DEFAULT '{}',   -- full ReorganizeProposal payload
    apply_result_json TEXT,                     -- ApplyResult payload, populated on accept
    rejection_reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    applied_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_memory_reorg_proposals_status
    ON memory_reorg_proposals(status);
CREATE INDEX IF NOT EXISTS idx_memory_reorg_proposals_created_at
    ON memory_reorg_proposals(created_at DESC);
