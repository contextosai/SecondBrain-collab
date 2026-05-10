-- music_integration_tables
CREATE TABLE IF NOT EXISTS music_provider_account (
    provider_name TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    config_json TEXT NOT NULL,
    last_sync_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS music_sync_run (
    run_id TEXT PRIMARY KEY,
    provider_name TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    stats_json TEXT,
    error_text TEXT
);

CREATE TABLE IF NOT EXISTS music_artist (
    provider_name TEXT NOT NULL,
    artist_id TEXT NOT NULL,
    name TEXT NOT NULL,
    uri TEXT,
    genres_json TEXT,
    metadata_json TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY(provider_name, artist_id)
);

CREATE TABLE IF NOT EXISTS music_track (
    provider_name TEXT NOT NULL,
    track_id TEXT NOT NULL,
    name TEXT NOT NULL,
    uri TEXT,
    duration_ms INTEGER,
    album_name TEXT,
    metadata_json TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY(provider_name, track_id)
);

CREATE TABLE IF NOT EXISTS music_track_artist (
    provider_name TEXT NOT NULL,
    track_id TEXT NOT NULL,
    artist_id TEXT NOT NULL,
    PRIMARY KEY(provider_name, track_id, artist_id),
    FOREIGN KEY(provider_name, track_id) REFERENCES music_track(provider_name, track_id) ON DELETE CASCADE,
    FOREIGN KEY(provider_name, artist_id) REFERENCES music_artist(provider_name, artist_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS music_listening_event (
    event_id TEXT PRIMARY KEY,
    provider_name TEXT NOT NULL,
    track_id TEXT NOT NULL,
    played_at TEXT NOT NULL,
    context_type TEXT,
    context_uri TEXT,
    duration_played_ms INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY(provider_name, track_id) REFERENCES music_track(provider_name, track_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_music_listening_event_played_at ON music_listening_event(played_at);
CREATE INDEX IF NOT EXISTS idx_music_listening_event_track ON music_listening_event(provider_name, track_id);

CREATE TABLE IF NOT EXISTS music_top_item_snapshot (
    snapshot_id TEXT PRIMARY KEY,
    provider_name TEXT NOT NULL,
    item_type TEXT NOT NULL, -- 'track' or 'artist'
    time_range TEXT NOT NULL, -- 'short_term', 'medium_term', 'long_term'
    item_id TEXT NOT NULL,
    rank_position INTEGER NOT NULL,
    snapshot_date TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS music_profile_snapshot (
    snapshot_id TEXT PRIMARY KEY,
    provider_name TEXT NOT NULL,
    profile_json TEXT NOT NULL,
    snapshot_date TEXT NOT NULL,
    created_at TEXT NOT NULL
);
