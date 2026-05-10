-- Runtime contract trace metadata for canonical events and chat tool calls

ALTER TABLE events ADD COLUMN trace_id TEXT;
ALTER TABLE events ADD COLUMN metadata_json TEXT;
CREATE INDEX IF NOT EXISTS idx_events_trace_id ON events(trace_id);

ALTER TABLE tool_calls ADD COLUMN trace_id TEXT;
ALTER TABLE tool_calls ADD COLUMN metadata_json TEXT;
CREATE INDEX IF NOT EXISTS idx_tool_calls_trace_id ON tool_calls(trace_id);
