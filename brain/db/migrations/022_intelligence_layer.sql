-- Intelligence layer: cross-session insights and user feedback for meta-cognition.

-- Insights: synthesized cross-session knowledge produced by the Dreamer.
CREATE TABLE IF NOT EXISTS insights (
    insight_id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'active',          -- active|pending|deprecated
    insight_type TEXT NOT NULL DEFAULT 'theme',     -- theme|pattern|gap|connection
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL UNIQUE,
    importance REAL NOT NULL DEFAULT 0.5,
    source_episode_ids_json TEXT NOT NULL DEFAULT '[]',
    source_memory_ids_json TEXT NOT NULL DEFAULT '[]',
    entities_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_insights_status ON insights(status);
CREATE INDEX IF NOT EXISTS idx_insights_type ON insights(insight_type);
CREATE INDEX IF NOT EXISTS idx_insights_importance ON insights(importance);
CREATE INDEX IF NOT EXISTS idx_insights_content_hash ON insights(content_hash);

-- FTS for insight search.
CREATE VIRTUAL TABLE IF NOT EXISTS insights_fts USING fts5(
    title,
    content,
    insight_id UNINDEXED,
    insight_type UNINDEXED,
    status UNINDEXED
);

CREATE TRIGGER IF NOT EXISTS insights_fts_insert AFTER INSERT ON insights BEGIN
    INSERT INTO insights_fts(title, content, insight_id, insight_type, status)
    VALUES (new.title, new.content, new.insight_id, new.insight_type, new.status);
END;

CREATE TRIGGER IF NOT EXISTS insights_fts_delete AFTER DELETE ON insights BEGIN
    DELETE FROM insights_fts WHERE insight_id = old.insight_id;
END;

CREATE TRIGGER IF NOT EXISTS insights_fts_update
AFTER UPDATE OF title, content, insight_type, status ON insights BEGIN
    DELETE FROM insights_fts WHERE insight_id = old.insight_id;
    INSERT INTO insights_fts(title, content, insight_id, insight_type, status)
    VALUES (new.title, new.content, new.insight_id, new.insight_type, new.status);
END;

-- Backfill FTS for any rows inserted before triggers existed.
INSERT INTO insights_fts(title, content, insight_id, insight_type, status)
SELECT i.title, i.content, i.insight_id, i.insight_type, i.status
FROM insights AS i
WHERE NOT EXISTS (
    SELECT 1 FROM insights_fts AS f WHERE f.insight_id = i.insight_id
);


-- Feedback: user corrections, ratings, and strategy tips.
CREATE TABLE IF NOT EXISTS feedback (
    feedback_id TEXT PRIMARY KEY,
    session_id TEXT,
    turn_id TEXT,
    feedback_type TEXT NOT NULL DEFAULT 'correction',  -- correction|rating|tip
    context_summary TEXT NOT NULL DEFAULT '',
    correction TEXT NOT NULL DEFAULT '',
    original_response TEXT NOT NULL DEFAULT '',
    applied INTEGER NOT NULL DEFAULT 0,
    strategy_adjustment TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_feedback_applied ON feedback(applied);
CREATE INDEX IF NOT EXISTS idx_feedback_type ON feedback(feedback_type);
CREATE INDEX IF NOT EXISTS idx_feedback_session ON feedback(session_id);
CREATE INDEX IF NOT EXISTS idx_feedback_created_at ON feedback(created_at DESC);
