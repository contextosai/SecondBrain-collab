-- Agent Registry: manifests, prompt packs, capabilities, tools, subagents
-- Supports CRUD + intent-based discovery for the AgentBuilder system.

CREATE TABLE IF NOT EXISTS agent_manifests (
    id          TEXT PRIMARY KEY,
    slug        TEXT NOT NULL,
    name        TEXT NOT NULL,
    version     TEXT NOT NULL DEFAULT '0.1.0',
    description TEXT NOT NULL DEFAULT '',
    author      TEXT,
    entrypoint  TEXT NOT NULL DEFAULT 'template_runtime',
    manifest_json TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'active',   -- active | requires_setup | archived
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_agent_manifests_slug
ON agent_manifests(slug);

CREATE INDEX IF NOT EXISTS idx_agent_manifests_status
ON agent_manifests(status);

CREATE TABLE IF NOT EXISTS agent_prompt_packs (
    pack_id     TEXT PRIMARY KEY,
    agent_id    TEXT NOT NULL REFERENCES agent_manifests(id) ON DELETE CASCADE,
    version     TEXT NOT NULL DEFAULT '0.1.0',
    pack_json   TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_agent_prompt_packs_agent
ON agent_prompt_packs(agent_id);

CREATE TABLE IF NOT EXISTS agent_capabilities (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id    TEXT NOT NULL REFERENCES agent_manifests(id) ON DELETE CASCADE,
    -- Capability kind values include intent, tag, domain, pattern, modality, safety_profile.
    kind        TEXT NOT NULL,
    value       TEXT NOT NULL,
    UNIQUE(agent_id, kind, value)
);

CREATE INDEX IF NOT EXISTS idx_agent_capabilities_intent
ON agent_capabilities(kind, value);

CREATE INDEX IF NOT EXISTS idx_agent_capabilities_agent
ON agent_capabilities(agent_id);

CREATE TABLE IF NOT EXISTS agent_tools (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id    TEXT NOT NULL REFERENCES agent_manifests(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL,    -- 'mcp_server' | 'local_tool'
    server_name TEXT,
    tool_name   TEXT,
    details_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_agent_tools_agent
ON agent_tools(agent_id);

CREATE TABLE IF NOT EXISTS agent_subagents (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    parent_agent_id   TEXT NOT NULL REFERENCES agent_manifests(id) ON DELETE CASCADE,
    child_agent_id    TEXT NOT NULL,
    role              TEXT NOT NULL DEFAULT '',
    when_to_call      TEXT NOT NULL DEFAULT '',
    UNIQUE(parent_agent_id, child_agent_id)
);

CREATE INDEX IF NOT EXISTS idx_agent_subagents_parent
ON agent_subagents(parent_agent_id);
