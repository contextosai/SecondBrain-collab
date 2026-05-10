-- Enable WAL mode for better concurrent read/write performance
-- WAL mode allows readers to not block writers and vice versa
PRAGMA journal_mode=WAL;

-- Add title column to chat_sessions for better session management
ALTER TABLE chat_sessions ADD COLUMN title TEXT;

-- Add message_count for quick stats without counting
ALTER TABLE chat_sessions ADD COLUMN message_count INTEGER DEFAULT 0;

-- Add updated_at for tracking last activity
ALTER TABLE chat_sessions ADD COLUMN updated_at TEXT;

-- Create index on updated_at for efficient listing
CREATE INDEX IF NOT EXISTS idx_chat_sessions_updated_at ON chat_sessions(updated_at DESC);

-- Add tokens_estimate to chat_messages for context management
ALTER TABLE chat_messages ADD COLUMN tokens_estimate INTEGER;

-- Add metadata column to chat_messages for extensibility
ALTER TABLE chat_messages ADD COLUMN metadata TEXT;

-- Create trigger to update session stats on message insert
CREATE TRIGGER IF NOT EXISTS trg_update_session_on_message
AFTER INSERT ON chat_messages
BEGIN
    UPDATE chat_sessions
    SET message_count = COALESCE(message_count, 0) + 1,
        updated_at = datetime('now')
    WHERE session_id = NEW.session_id;
END;

-- Initialize updated_at for existing sessions
UPDATE chat_sessions SET updated_at = created_at WHERE updated_at IS NULL;

-- Initialize message_count for existing sessions
UPDATE chat_sessions
SET message_count = (
    SELECT COUNT(*) FROM chat_messages WHERE chat_messages.session_id = chat_sessions.session_id
)
WHERE message_count IS NULL OR message_count = 0;
