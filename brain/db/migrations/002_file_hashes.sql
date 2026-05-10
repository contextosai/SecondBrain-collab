-- File hashes for incremental ingest
-- Tracks file content and mtime to skip unchanged files

CREATE TABLE IF NOT EXISTS file_hashes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE,
    content_hash TEXT NOT NULL,
    mtime REAL NOT NULL,
    size INTEGER NOT NULL,
    chunk_count INTEGER NOT NULL DEFAULT 0,
    last_ingest_at TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_file_hashes_path ON file_hashes(path);
CREATE INDEX IF NOT EXISTS idx_file_hashes_content_hash ON file_hashes(content_hash);
