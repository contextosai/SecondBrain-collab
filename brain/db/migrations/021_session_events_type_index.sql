-- Accelerate error-event scans for doctor/CLI diagnostics.
CREATE INDEX IF NOT EXISTS idx_session_events_type_event
ON session_events(type, event_id);
