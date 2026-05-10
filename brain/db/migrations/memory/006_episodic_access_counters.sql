-- Migration 006: Episodic access counters
-- Adds per-event reference counters so the promotion engine can replace
-- the entity-overlap proxy in MemoryStoreSource.iter_episodic() with a
-- real "this event was accessed N times" signal.

ALTER TABLE episodic_events ADD COLUMN access_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE episodic_events ADD COLUMN last_accessed_at TEXT;

-- Index: fast filter on access_count for promotion candidate scans.
CREATE INDEX IF NOT EXISTS idx_ee_access_count ON episodic_events(access_count);
