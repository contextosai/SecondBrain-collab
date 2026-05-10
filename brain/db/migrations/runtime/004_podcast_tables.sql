-- podcast tables for music integration
CREATE TABLE IF NOT EXISTS music_podcast_show (
    provider_name TEXT NOT NULL,
    show_id TEXT NOT NULL,
    name TEXT NOT NULL,
    publisher TEXT,
    uri TEXT,
    description TEXT,
    total_episodes INTEGER,
    metadata_json TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY(provider_name, show_id)
);

CREATE TABLE IF NOT EXISTS music_podcast_episode (
    provider_name TEXT NOT NULL,
    episode_id TEXT NOT NULL,
    show_id TEXT NOT NULL,
    name TEXT NOT NULL,
    uri TEXT,
    duration_ms INTEGER,
    release_date TEXT,
    description TEXT,
    metadata_json TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY(provider_name, episode_id),
    FOREIGN KEY(provider_name, show_id) REFERENCES music_podcast_show(provider_name, show_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_podcast_episode_show ON music_podcast_episode(provider_name, show_id);
