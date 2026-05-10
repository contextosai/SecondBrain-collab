-- Context refinery tables: raw artifacts, normalized segments, scores, promotions, and typed knowledge.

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

CREATE INDEX IF NOT EXISTS idx_raw_artifacts_checksum ON raw_artifacts(checksum);
CREATE INDEX IF NOT EXISTS idx_raw_artifacts_source_type ON raw_artifacts(source_type);
CREATE INDEX IF NOT EXISTS idx_raw_artifacts_extraction_status ON raw_artifacts(extraction_status);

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

CREATE INDEX IF NOT EXISTS idx_normalized_segments_artifact ON normalized_segments(artifact_id);
CREATE INDEX IF NOT EXISTS idx_normalized_segments_type ON normalized_segments(segment_type);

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

CREATE INDEX IF NOT EXISTS idx_segment_scores_classification ON segment_scores(classification_label);
CREATE INDEX IF NOT EXISTS idx_segment_scores_utility ON segment_scores(utility_score);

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

CREATE INDEX IF NOT EXISTS idx_promotion_records_segment ON promotion_records(segment_id);
CREATE INDEX IF NOT EXISTS idx_promotion_records_type_status ON promotion_records(promotion_type, status);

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

CREATE INDEX IF NOT EXISTS idx_facts_subject_predicate ON facts(subject, predicate);
CREATE INDEX IF NOT EXISTS idx_facts_validity ON facts(validity_start, validity_end);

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

CREATE INDEX IF NOT EXISTS idx_workflow_assets_type ON workflow_assets(workflow_type);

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

CREATE INDEX IF NOT EXISTS idx_evidence_links_target ON evidence_links(target_type, target_id);
CREATE INDEX IF NOT EXISTS idx_evidence_links_artifact_segment ON evidence_links(artifact_id, segment_id);
