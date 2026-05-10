-- Canonical event lineage + context graph + decision/task catalog tables

CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    ts TEXT NOT NULL,
    event_type TEXT NOT NULL,
    actor TEXT NOT NULL,
    session_id TEXT,
    inputs_json TEXT,
    outputs_json TEXT,
    artifacts_json TEXT,
    status TEXT NOT NULL,
    latency_ms INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_type ON events(event_type);
CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_id);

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

CREATE UNIQUE INDEX IF NOT EXISTS idx_graph_edge_unique
ON graph_edges(from_node_id, to_node_id, edge_type, COALESCE(evidence_path, ''), COALESCE(evidence_line, -1));
CREATE INDEX IF NOT EXISTS idx_graph_nodes_type ON graph_nodes(node_type);
CREATE INDEX IF NOT EXISTS idx_graph_nodes_name ON graph_nodes(name);
CREATE INDEX IF NOT EXISTS idx_graph_edges_from ON graph_edges(from_node_id);
CREATE INDEX IF NOT EXISTS idx_graph_edges_to ON graph_edges(to_node_id);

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

CREATE INDEX IF NOT EXISTS idx_decision_project ON decision_catalog(project);
CREATE INDEX IF NOT EXISTS idx_decision_source ON decision_catalog(source_path);

CREATE TABLE IF NOT EXISTS task_graphs (
    task_graph_id TEXT PRIMARY KEY,
    goal TEXT NOT NULL,
    risk_level TEXT NOT NULL,
    status TEXT NOT NULL,
    metadata_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_graph_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT,
    dependencies_json TEXT,
    tool_requirements_json TEXT,
    write_action INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    output_json TEXT,
    FOREIGN KEY(task_graph_id) REFERENCES task_graphs(task_graph_id)
);

CREATE INDEX IF NOT EXISTS idx_task_steps_graph ON task_steps(task_graph_id);
