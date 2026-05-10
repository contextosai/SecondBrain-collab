CREATE TABLE IF NOT EXISTS a2a_task_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(task_id, sequence)
);

CREATE INDEX IF NOT EXISTS idx_a2a_task_events_task_sequence
ON a2a_task_events(task_id, sequence ASC);
