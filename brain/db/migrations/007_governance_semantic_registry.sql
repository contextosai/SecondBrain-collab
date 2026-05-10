-- Semantic identity, lineage, governance, caching, and registry foundations

CREATE TABLE IF NOT EXISTS entity_registry (
    semantic_id TEXT PRIMARY KEY,
    internal_type TEXT NOT NULL,
    internal_id TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    metadata_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_entity_registry_internal
ON entity_registry(internal_type, internal_id, version);

CREATE TABLE IF NOT EXISTS lineage_links (
    link_id TEXT PRIMARY KEY,
    from_semantic_id TEXT NOT NULL,
    to_semantic_id TEXT NOT NULL,
    relation_type TEXT NOT NULL,
    metadata_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY(from_semantic_id) REFERENCES entity_registry(semantic_id),
    FOREIGN KEY(to_semantic_id) REFERENCES entity_registry(semantic_id)
);

CREATE INDEX IF NOT EXISTS idx_lineage_from ON lineage_links(from_semantic_id);
CREATE INDEX IF NOT EXISTS idx_lineage_to ON lineage_links(to_semantic_id);
CREATE INDEX IF NOT EXISTS idx_lineage_relation ON lineage_links(relation_type);

CREATE TABLE IF NOT EXISTS ontology_entities (
    entity_type TEXT PRIMARY KEY,
    description TEXT,
    attributes_json TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ontology_relations (
    relation_type TEXT PRIMARY KEY,
    from_entity_type TEXT NOT NULL,
    to_entity_type TEXT NOT NULL,
    description TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS glossary_terms (
    canonical_id TEXT PRIMARY KEY,
    term TEXT NOT NULL,
    aliases_json TEXT,
    definition TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_glossary_term ON glossary_terms(term);

CREATE TABLE IF NOT EXISTS schema_registry (
    schema_id TEXT PRIMARY KEY,
    namespace TEXT NOT NULL,
    version INTEGER NOT NULL,
    schema_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    deprecated_at TEXT,
    replacement_schema_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_schema_registry_ns_ver
ON schema_registry(namespace, version);

CREATE TABLE IF NOT EXISTS consent_records (
    consent_id TEXT PRIMARY KEY,
    subject_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    granted INTEGER NOT NULL,
    source TEXT,
    expires_at TEXT,
    metadata_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_consent_subject_scope
ON consent_records(subject_id, scope);

CREATE TABLE IF NOT EXISTS action_cache (
    cache_key TEXT PRIMARY KEY,
    capability TEXT NOT NULL,
    args_hash TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_action_cache_capability ON action_cache(capability);
CREATE INDEX IF NOT EXISTS idx_action_cache_expires ON action_cache(expires_at);

CREATE TABLE IF NOT EXISTS decision_policies (
    policy_id TEXT PRIMARY KEY,
    strategy TEXT NOT NULL,
    min_confidence REAL NOT NULL DEFAULT 0.0,
    require_evidence INTEGER NOT NULL DEFAULT 1,
    require_human_approval INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
