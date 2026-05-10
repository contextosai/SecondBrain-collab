CREATE TABLE IF NOT EXISTS apple_mail_cache (
    message_id TEXT PRIMARY KEY,
    stable_ref TEXT NOT NULL UNIQUE,
    account_name TEXT,
    mailbox TEXT,
    subject TEXT NOT NULL DEFAULT '',
    sender_name TEXT,
    sender_email TEXT,
    received_at TEXT,
    sent_at TEXT,
    unread INTEGER NOT NULL DEFAULT 0,
    flagged INTEGER NOT NULL DEFAULT 0,
    body_preview TEXT NOT NULL DEFAULT '',
    body_text TEXT,
    source_mode TEXT NOT NULL DEFAULT 'native',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    indexed_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS apple_mail_fts USING fts5(
    subject,
    sender_name,
    sender_email,
    body_preview,
    body_text,
    message_id UNINDEXED
);

CREATE TABLE IF NOT EXISTS captures (
    capture_id TEXT PRIMARY KEY,
    captured_at TEXT NOT NULL,
    source_type TEXT NOT NULL,
    source_ref TEXT,
    title_hint TEXT,
    raw_text TEXT,
    checksum TEXT,
    user_intent TEXT NOT NULL DEFAULT 'unknown',
    tags_json TEXT NOT NULL DEFAULT '[]',
    project_hint TEXT,
    people_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'received',
    failure_reason TEXT,
    note_id TEXT,
    vault_path TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    routing_decision TEXT NOT NULL DEFAULT 'raw_only',
    promotion_state TEXT NOT NULL DEFAULT 'none',
    utility_score REAL NOT NULL DEFAULT 0.0,
    trust_score REAL NOT NULL DEFAULT 0.0,
    durability_score REAL NOT NULL DEFAULT 0.0,
    novelty_score REAL NOT NULL DEFAULT 0.0,
    routing_reasons_json TEXT NOT NULL DEFAULT '[]'
);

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

CREATE TABLE IF NOT EXISTS context_items (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    layer TEXT NOT NULL,
    source_uri TEXT,
    hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS decision_catalog (
    decision_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    rationale TEXT,
    alternatives_json TEXT,
    impacted_entities_json TEXT,
    source_path TEXT NOT NULL,
    line_no INTEGER,
    project TEXT,
    created_at TEXT NOT NULL
);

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

CREATE TABLE IF NOT EXISTS distilled_artifacts (
    artifact_id TEXT PRIMARY KEY,
    capture_id TEXT NOT NULL,
    artifact_type TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0.5,
    utility_score REAL NOT NULL DEFAULT 0.0,
    trust_score REAL NOT NULL DEFAULT 0.0,
    durability_score REAL NOT NULL DEFAULT 0.0,
    novelty_score REAL NOT NULL DEFAULT 0.0,
    entities_json TEXT NOT NULL DEFAULT '[]',
    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(capture_id) REFERENCES captures(capture_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS entity_registry (
    semantic_id TEXT PRIMARY KEY,
    internal_type TEXT NOT NULL,
    internal_id TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    metadata_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence_links (
    evidence_id TEXT PRIMARY KEY,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    artifact_id TEXT,
    segment_id TEXT,
    evidence_rank INTEGER,
    evidence_role TEXT,
    quote_text TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS facts (
    fact_id TEXT PRIMARY KEY,
    namespace TEXT,
    subject TEXT,
    predicate TEXT,
    object_text TEXT,
    canonical_text TEXT NOT NULL,
    confidence REAL,
    validity_start TEXT,
    validity_end TEXT,
    last_verified_at TEXT,
    superseded_by TEXT,
    source_priority REAL,
    metadata_json TEXT NOT NULL DEFAULT '{}'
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

CREATE TABLE IF NOT EXISTS graph_nodes (
    node_id TEXT PRIMARY KEY,
    node_type TEXT NOT NULL,
    name TEXT NOT NULL,
    source_path TEXT,
    metadata_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS graph_edges (
    edge_id TEXT PRIMARY KEY,
    from_node_id TEXT NOT NULL,
    to_node_id TEXT NOT NULL,
    edge_type TEXT NOT NULL,
    evidence_path TEXT,
    evidence_line INTEGER,
    metadata_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY(from_node_id) REFERENCES graph_nodes(node_id),
    FOREIGN KEY(to_node_id) REFERENCES graph_nodes(node_id)
);

CREATE TABLE IF NOT EXISTS indriya_sources (
    source_id TEXT PRIMARY KEY,
    profile_id TEXT NOT NULL UNIQUE,
    enabled INTEGER NOT NULL DEFAULT 0,
    display_name TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    config_json TEXT NOT NULL DEFAULT '{}',
    compute_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'idle',
    last_run_at TEXT,
    last_success_at TEXT,
    last_error TEXT,
    items_seen INTEGER NOT NULL DEFAULT 0,
    items_ingested INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ingest_sources (
    source_id INTEGER PRIMARY KEY AUTOINCREMENT,
    root_path TEXT NOT NULL UNIQUE,
    label TEXT,
    recursive INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    refresh_interval_minutes INTEGER NOT NULL DEFAULT 30,
    added_at TEXT NOT NULL DEFAULT (datetime('now')),
    last_refreshed_at TEXT,
    last_refresh_files INTEGER NOT NULL DEFAULT 0,
    last_refresh_chunks INTEGER NOT NULL DEFAULT 0,
    last_refresh_skipped INTEGER NOT NULL DEFAULT 0,
    last_refresh_errors INTEGER NOT NULL DEFAULT 0
);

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

CREATE TABLE IF NOT EXISTS raw_artifacts (
    artifact_id TEXT PRIMARY KEY,
    source_type TEXT NOT NULL,
    source_uri TEXT,
    source_namespace TEXT,
    content_type TEXT,
    title TEXT,
    author TEXT,
    created_at TEXT,
    updated_at TEXT,
    ingested_at TEXT NOT NULL,
    checksum TEXT,
    sensitivity TEXT,
    language TEXT,
    extraction_status TEXT,
    session_id TEXT,
    trace_id TEXT,
    parent_artifact_id TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    body_text TEXT,
    body_bytes_path TEXT
);

CREATE TABLE IF NOT EXISTS normalized_segments (
    segment_id TEXT PRIMARY KEY,
    artifact_id TEXT NOT NULL,
    segment_index INTEGER NOT NULL,
    segment_type TEXT NOT NULL,
    heading_path TEXT,
    speaker TEXT,
    start_offset INTEGER,
    end_offset INTEGER,
    normalized_text TEXT NOT NULL,
    raw_text TEXT,
    tokens_estimate INTEGER,
    language TEXT,
    quoted_fraction REAL NOT NULL DEFAULT 0.0,
    boilerplate_fraction REAL NOT NULL DEFAULT 0.0,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY(artifact_id) REFERENCES raw_artifacts(artifact_id) ON DELETE CASCADE,
    UNIQUE(artifact_id, segment_index)
);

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

CREATE TABLE IF NOT EXISTS open_loop_items (
    open_loop_id TEXT PRIMARY KEY,
    capture_id TEXT,
    artifact_id TEXT,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    owner TEXT,
    due_hint TEXT,
    priority REAL NOT NULL DEFAULT 0.5,
    entities_json TEXT NOT NULL DEFAULT '[]',
    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(capture_id) REFERENCES captures(capture_id) ON DELETE SET NULL,
    FOREIGN KEY(artifact_id) REFERENCES distilled_artifacts(artifact_id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS promotion_records (
    promotion_id TEXT PRIMARY KEY,
    segment_id TEXT NOT NULL,
    promotion_type TEXT NOT NULL,
    status TEXT NOT NULL,
    confidence REAL,
    created_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY(segment_id) REFERENCES normalized_segments(segment_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS registry_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL,
    snapshot_name TEXT NOT NULL DEFAULT 'active',
    payload_json TEXT NOT NULL,
    source TEXT,
    description TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(scope, snapshot_name)
);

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

CREATE TABLE IF NOT EXISTS segment_scores (
    segment_id TEXT PRIMARY KEY,
    signal_score REAL NOT NULL DEFAULT 0.0,
    specificity_score REAL NOT NULL DEFAULT 0.0,
    durability_score REAL NOT NULL DEFAULT 0.0,
    actionability_score REAL NOT NULL DEFAULT 0.0,
    authority_score REAL NOT NULL DEFAULT 0.0,
    freshness_score REAL NOT NULL DEFAULT 0.0,
    redundancy_score REAL NOT NULL DEFAULT 0.0,
    noise_score REAL NOT NULL DEFAULT 0.0,
    evidence_score REAL NOT NULL DEFAULT 0.0,
    utility_score REAL NOT NULL DEFAULT 0.0,
    classification_label TEXT NOT NULL,
    scoring_version TEXT NOT NULL,
    reasoning_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY(segment_id) REFERENCES normalized_segments(segment_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS workflow_assets (
    workflow_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    workflow_type TEXT,
    trigger_patterns_json TEXT NOT NULL DEFAULT '[]',
    steps_markdown TEXT,
    steps_json TEXT,
    prerequisites_json TEXT NOT NULL DEFAULT '[]',
    expected_outputs_json TEXT NOT NULL DEFAULT '[]',
    confidence REAL,
    validity_start TEXT,
    validity_end TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TRIGGER IF NOT EXISTS apple_mail_fts_delete AFTER DELETE ON apple_mail_cache BEGIN
    DELETE FROM apple_mail_fts WHERE message_id = old.message_id;
END;

CREATE TRIGGER IF NOT EXISTS apple_mail_fts_insert AFTER INSERT ON apple_mail_cache BEGIN
    INSERT INTO apple_mail_fts(subject, sender_name, sender_email, body_preview, body_text, message_id)
    VALUES (new.subject, new.sender_name, new.sender_email, new.body_preview, new.body_text, new.message_id);
END;

CREATE TRIGGER IF NOT EXISTS apple_mail_fts_update
AFTER UPDATE OF subject, sender_name, sender_email, body_preview, body_text ON apple_mail_cache BEGIN
    DELETE FROM apple_mail_fts WHERE message_id = old.message_id;
    INSERT INTO apple_mail_fts(subject, sender_name, sender_email, body_preview, body_text, message_id)
    VALUES (new.subject, new.sender_name, new.sender_email, new.body_preview, new.body_text, new.message_id);
END;
