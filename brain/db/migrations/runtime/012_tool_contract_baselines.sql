-- Persist operator-approved tool contract baselines for runtime governance.

CREATE TABLE IF NOT EXISTS runtime_tool_contract_baselines (
    surface TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    contract_fingerprint TEXT NOT NULL,
    contract_payload_json TEXT NOT NULL DEFAULT '{}',
    safety_class TEXT NOT NULL DEFAULT '',
    side_effect_level TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    approved_by TEXT NOT NULL DEFAULT '',
    approved_reason TEXT NOT NULL DEFAULT '',
    approved_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (surface, tool_name)
);

CREATE INDEX IF NOT EXISTS idx_runtime_tool_contract_baselines_surface
ON runtime_tool_contract_baselines(surface, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_runtime_tool_contract_baselines_fingerprint
ON runtime_tool_contract_baselines(contract_fingerprint);
