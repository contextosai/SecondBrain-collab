-- Session persistence schema extensions
-- Adds tables for tracking chat sessions with full history support

-- Session metadata table
CREATE TABLE IF NOT EXISTS chat_sessions_v2 (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT UNIQUE NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    provider TEXT,
    model TEXT,
    web_mode TEXT DEFAULT 'auto',
    title TEXT,
    tags TEXT,  -- JSON array
    message_count INTEGER DEFAULT 0,
    total_tokens_estimate INTEGER DEFAULT 0,
    compacted_at TEXT,
    extra TEXT  -- JSON object for extensibility
);

-- Session messages table (normalized for efficient queries)
CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    tokens_estimate INTEGER,
    metadata TEXT,  -- JSON object
    FOREIGN KEY (session_id) REFERENCES chat_sessions_v2(session_id) ON DELETE CASCADE
);

-- Context compaction history
CREATE TABLE IF NOT EXISTS context_compactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    compacted_at TEXT NOT NULL DEFAULT (datetime('now')),
    messages_before INTEGER NOT NULL,
    messages_after INTEGER NOT NULL,
    tokens_before INTEGER NOT NULL,
    tokens_after INTEGER NOT NULL,
    summary TEXT,
    FOREIGN KEY (session_id) REFERENCES chat_sessions_v2(session_id) ON DELETE CASCADE
);

-- Indexes for efficient queries
CREATE INDEX IF NOT EXISTS idx_chat_sessions_v2_updated ON chat_sessions_v2(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_context_compactions_session ON context_compactions(session_id);

-- Trigger to update session timestamp on message insert
CREATE TRIGGER IF NOT EXISTS update_session_on_message
AFTER INSERT ON chat_messages
BEGIN
    UPDATE chat_sessions_v2
    SET updated_at = datetime('now'),
        message_count = message_count + 1
    WHERE session_id = NEW.session_id;
END;
