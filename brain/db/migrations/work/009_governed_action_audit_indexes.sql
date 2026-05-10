CREATE INDEX IF NOT EXISTS idx_governed_actions_source
ON governed_actions(source_type, source_ref);

CREATE INDEX IF NOT EXISTS idx_governed_actions_trace
ON governed_actions(trace_id);

CREATE INDEX IF NOT EXISTS idx_governed_actions_target_status
ON governed_actions(target, status);

CREATE INDEX IF NOT EXISTS idx_governed_actions_created_at
ON governed_actions(created_at DESC);
