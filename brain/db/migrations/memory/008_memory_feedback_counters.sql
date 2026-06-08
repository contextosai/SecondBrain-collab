-- Migration 008: Long-term memory feedback counters
-- Closes the trust feedback loop: a memory that was retrieved and judged
-- helpful/unhelpful accrues a signal that the retriever folds into ranking
-- (see brain/memory/retriever.py trust adjustment and models.compute_trust_score).
-- Counters start at 0 → derived trust_score starts at the 0.5 prior, so
-- unrated memories rank exactly as before this migration.

ALTER TABLE long_term_memories ADD COLUMN helpful_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE long_term_memories ADD COLUMN unhelpful_count INTEGER NOT NULL DEFAULT 0;

-- Index: fast scans for low-trust / frequently-rated memories during review.
CREATE INDEX IF NOT EXISTS idx_ltm_feedback
    ON long_term_memories(helpful_count, unhelpful_count);
