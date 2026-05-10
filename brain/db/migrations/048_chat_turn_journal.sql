-- Per-turn structured journal for sb chat reliability diagnostics.
-- Every turn gets one row; tool summary and transport warnings are stored
-- as JSON blobs so we can query without schema churn.

CREATE TABLE IF NOT EXISTS chat_turn_journal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    turn_id TEXT NOT NULL,           -- UUID per turn
    session_id TEXT NOT NULL,
    trace_id TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    model_requested TEXT NOT NULL DEFAULT '',
    model_actual TEXT NOT NULL DEFAULT '',
    phase TEXT NOT NULL DEFAULT 'done',
    retry_index INTEGER NOT NULL DEFAULT 0,
    fallback_reason TEXT NOT NULL DEFAULT '',
    abort_reason TEXT NOT NULL DEFAULT '',
    latency_ms INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    num_llm_calls INTEGER NOT NULL DEFAULT 0,
    terminal_reason TEXT NOT NULL DEFAULT '',
    degraded INTEGER NOT NULL DEFAULT 0,         -- bool: 0/1
    transport_warnings_json TEXT NOT NULL DEFAULT '[]',
    tool_summary_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    completed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_chat_turn_journal_session_id
    ON chat_turn_journal(session_id);
CREATE INDEX IF NOT EXISTS idx_chat_turn_journal_turn_id
    ON chat_turn_journal(turn_id);
CREATE INDEX IF NOT EXISTS idx_chat_turn_journal_created_at
    ON chat_turn_journal(created_at);
CREATE INDEX IF NOT EXISTS idx_chat_turn_journal_degraded
    ON chat_turn_journal(degraded)
    WHERE degraded = 1;
