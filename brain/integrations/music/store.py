"""Persistent store for music models."""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, domain_migrations_dir, resolve_db_path
from brain.integrations.music.models import (
    MusicArtist,
    MusicListeningEvent,
    MusicTrack,
    PodcastEpisode,
    PodcastShow,
)
from brain.state.db import get_connection


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class MusicStore:
    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
        run_migrations(self.db_path, migrations_dir=domain_migrations_dir(StateDatabase.RUNTIME))

    def upsert_provider_account(
        self, provider_name: str, status: str, config: Dict[str, Any]
    ) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO music_provider_account (
                    provider_name, status, config_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(provider_name) DO UPDATE SET
                    status = excluded.status,
                    config_json = excluded.config_json,
                    updated_at = excluded.updated_at
                """,
                (provider_name, status, json.dumps(config), _utc_now(), _utc_now()),
            )

    def get_provider_account(self, provider_name: str) -> Optional[Dict[str, Any]]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM music_provider_account WHERE provider_name = ?", (provider_name,)
            ).fetchone()
            if not row:
                return None
            return {
                "provider_name": row["provider_name"],
                "status": row["status"],
                "config": json.loads(row["config_json"]),
                "last_sync_at": row["last_sync_at"],
                "updated_at": row["updated_at"],
                "created_at": row["created_at"],
            }

    def list_connected_providers(self) -> List[Dict[str, Any]]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM music_provider_account WHERE status = 'connected'"
            ).fetchall()
            return [
                {
                    "provider_name": row["provider_name"],
                    "status": row["status"],
                    "last_sync_at": row["last_sync_at"],
                    "updated_at": row["updated_at"],
                }
                for row in rows
            ]

    def record_sync_run(
        self,
        provider_name: str,
        status: str,
        stats: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None,
    ) -> str:
        run_id = f"sync_{uuid4().hex[:12]}"
        now = _utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO music_sync_run (run_id, provider_name, status, started_at, ended_at, stats_json, error_text)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,  # noqa: E501
                (
                    run_id,
                    provider_name,
                    status,
                    now,
                    now,
                    json.dumps(stats) if stats else None,
                    error,
                ),
            )
            # Also update last_sync_at on the provider account
            if status == "success":
                conn.execute(
                    "UPDATE music_provider_account SET last_sync_at = ? WHERE provider_name = ?",
                    (now, provider_name),
                )
        return run_id

    def upsert_artist(self, artist: MusicArtist) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO music_artist (
                    provider_name, artist_id, name, uri, genres_json, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider_name, artist_id) DO UPDATE SET
                    name = excluded.name,
                    uri = excluded.uri,
                    genres_json = excluded.genres_json,
                    metadata_json = excluded.metadata_json
                """,
                (
                    artist.provider_name,
                    artist.artist_id,
                    artist.name,
                    artist.uri,
                    json.dumps(artist.genres),
                    json.dumps(artist.metadata) if artist.metadata else None,
                    _utc_now(),
                ),
            )

    def upsert_track(self, track: MusicTrack) -> None:
        for artist in track.artists:
            self.upsert_artist(artist)

        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO music_track (
                    provider_name, track_id, name, uri, duration_ms, album_name, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider_name, track_id) DO UPDATE SET
                    name = excluded.name,
                    uri = excluded.uri,
                    duration_ms = excluded.duration_ms,
                    album_name = excluded.album_name,
                    metadata_json = excluded.metadata_json
                """,  # noqa: E501
                (
                    track.provider_name,
                    track.track_id,
                    track.name,
                    track.uri,
                    track.duration_ms,
                    track.album_name,
                    json.dumps(track.metadata) if track.metadata else None,
                    _utc_now(),
                ),
            )
            for artist in track.artists:
                conn.execute(
                    """
                    INSERT INTO music_track_artist (provider_name, track_id, artist_id)
                    VALUES (?, ?, ?)
                    ON CONFLICT(provider_name, track_id, artist_id) DO NOTHING
                    """,
                    (track.provider_name, track.track_id, artist.artist_id),
                )

    def get_track(self, provider_name: str, track_id: str) -> Optional[MusicTrack]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM music_track WHERE provider_name = ? AND track_id = ?",
                (provider_name, track_id),
            ).fetchone()
            if not row:
                return None

            artist_rows = conn.execute(
                """
                SELECT a.* FROM music_artist a
                JOIN music_track_artist t on a.provider_name = t.provider_name AND a.artist_id = t.artist_id
                WHERE t.provider_name = ? AND t.track_id = ?
                """,  # noqa: E501
                (provider_name, track_id),
            ).fetchall()

            artists = tuple(
                MusicArtist(
                    provider_name=ar["provider_name"],
                    artist_id=ar["artist_id"],
                    name=ar["name"],
                    uri=ar["uri"],
                    genres=tuple(json.loads(ar["genres_json"])) if ar["genres_json"] else (),
                    metadata=json.loads(ar["metadata_json"]) if ar["metadata_json"] else None,
                )
                for ar in artist_rows
            )

            return MusicTrack(
                provider_name=row["provider_name"],
                track_id=row["track_id"],
                name=row["name"],
                uri=row["uri"],
                duration_ms=row["duration_ms"],
                album_name=row["album_name"],
                metadata=json.loads(row["metadata_json"]) if row["metadata_json"] else None,
                artists=artists,
            )

    def insert_listening_events(self, events: List[MusicListeningEvent]) -> None:
        if not events:
            return

        with get_connection(self.db_path) as conn:
            for ev in events:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO music_listening_event (
                        event_id, provider_name, track_id, played_at, context_type, context_uri, duration_played_ms, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,  # noqa: E501
                    (
                        ev.event_id,
                        ev.provider_name,
                        ev.track.track_id,
                        ev.played_at,
                        ev.context_type,
                        ev.context_uri,
                        ev.duration_played_ms,
                        _utc_now(),
                    ),
                )

    def get_recent_listening(
        self, provider_name: Optional[str] = None, limit: int = 50
    ) -> List[MusicListeningEvent]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            if provider_name:
                rows = conn.execute(
                    "SELECT * FROM music_listening_event WHERE provider_name = ? ORDER BY played_at DESC LIMIT ?",  # noqa: E501
                    (provider_name, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM music_listening_event ORDER BY played_at DESC LIMIT ?", (limit,)
                ).fetchall()

            events = []
            for row in rows:
                track = self.get_track(row["provider_name"], row["track_id"])
                if track:
                    events.append(
                        MusicListeningEvent(
                            event_id=row["event_id"],
                            provider_name=row["provider_name"],
                            track=track,
                            played_at=row["played_at"],
                            context_type=row["context_type"],
                            context_uri=row["context_uri"],
                            duration_played_ms=row["duration_played_ms"],
                        )
                    )
            return events

    def save_top_item_snapshots(
        self, provider_name: str, item_type: str, time_range: str, ids: List[str]
    ) -> None:
        snapshot_date = _utc_now()
        with get_connection(self.db_path) as conn:
            for idx, item_id in enumerate(ids):
                conn.execute(
                    """
                    INSERT INTO music_top_item_snapshot (
                        snapshot_id, provider_name, item_type, time_range, item_id, rank_position, snapshot_date, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,  # noqa: E501
                    (
                        f"snap_{uuid4().hex[:12]}",
                        provider_name,
                        item_type,
                        time_range,
                        item_id,
                        idx + 1,
                        snapshot_date,
                        _utc_now(),
                    ),
                )

    def save_profile_snapshot(self, provider_name: str, profile: Dict[str, Any]) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO music_profile_snapshot (
                    snapshot_id, provider_name, profile_json, snapshot_date, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    f"pro_{uuid4().hex[:12]}",
                    provider_name,
                    json.dumps(profile),
                    _utc_now(),
                    _utc_now(),
                ),
            )

    def get_latest_profile_snapshot(self, provider_name: str) -> Optional[Dict[str, Any]]:
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                "SELECT profile_json FROM music_profile_snapshot WHERE provider_name = ? ORDER BY snapshot_date DESC LIMIT 1",  # noqa: E501
                (provider_name,),
            ).fetchone()
            if row:
                return json.loads(row[0])
            return None

    # ------------------------------------------------------------------
    # Podcast store methods
    # ------------------------------------------------------------------

    def upsert_show(self, show: PodcastShow) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO music_podcast_show (
                    provider_name, show_id, name, publisher, uri, description,
                    total_episodes, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider_name, show_id) DO UPDATE SET
                    name = excluded.name,
                    publisher = excluded.publisher,
                    uri = excluded.uri,
                    description = excluded.description,
                    total_episodes = excluded.total_episodes,
                    metadata_json = excluded.metadata_json
                """,
                (
                    show.provider_name,
                    show.show_id,
                    show.name,
                    show.publisher,
                    show.uri,
                    show.description,
                    show.total_episodes,
                    json.dumps(show.metadata) if show.metadata else None,
                    _utc_now(),
                ),
            )

    def upsert_episode(self, episode: PodcastEpisode) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO music_podcast_episode (
                    provider_name, episode_id, show_id, name, uri,
                    duration_ms, release_date, description, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider_name, episode_id) DO UPDATE SET
                    name = excluded.name,
                    uri = excluded.uri,
                    duration_ms = excluded.duration_ms,
                    release_date = excluded.release_date,
                    description = excluded.description,
                    metadata_json = excluded.metadata_json
                """,
                (
                    episode.provider_name,
                    episode.episode_id,
                    episode.show_id,
                    episode.name,
                    episode.uri,
                    episode.duration_ms,
                    episode.release_date,
                    episode.description,
                    json.dumps(episode.metadata) if episode.metadata else None,
                    _utc_now(),
                ),
            )

    def get_saved_shows(self, provider_name: str) -> List[PodcastShow]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM music_podcast_show WHERE provider_name = ? ORDER BY name",
                (provider_name,),
            ).fetchall()
            return [
                PodcastShow(
                    provider_name=row["provider_name"],
                    show_id=row["show_id"],
                    name=row["name"],
                    publisher=row["publisher"],
                    uri=row["uri"],
                    description=row["description"],
                    total_episodes=row["total_episodes"],
                    metadata=json.loads(row["metadata_json"]) if row["metadata_json"] else None,
                )
                for row in rows
            ]

    def get_recent_episodes(self, provider_name: str, limit: int = 20) -> List[PodcastEpisode]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM music_podcast_episode WHERE provider_name = ? ORDER BY release_date DESC LIMIT ?",  # noqa: E501
                (provider_name, limit),
            ).fetchall()
            return [
                PodcastEpisode(
                    provider_name=row["provider_name"],
                    episode_id=row["episode_id"],
                    show_id=row["show_id"],
                    name=row["name"],
                    uri=row["uri"],
                    duration_ms=row["duration_ms"],
                    release_date=row["release_date"],
                    description=row["description"],
                    metadata=json.loads(row["metadata_json"]) if row["metadata_json"] else None,
                )
                for row in rows
            ]

    def purge_provider_data(self, provider_name: str) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                "DELETE FROM music_podcast_episode WHERE provider_name = ?", (provider_name,)
            )
            conn.execute("DELETE FROM music_podcast_show WHERE provider_name = ?", (provider_name,))
            conn.execute(
                "DELETE FROM music_profile_snapshot WHERE provider_name = ?", (provider_name,)
            )
            conn.execute(
                "DELETE FROM music_top_item_snapshot WHERE provider_name = ?", (provider_name,)
            )
            conn.execute(
                "DELETE FROM music_listening_event WHERE provider_name = ?", (provider_name,)
            )
            conn.execute("DELETE FROM music_track_artist WHERE provider_name = ?", (provider_name,))
            conn.execute("DELETE FROM music_track WHERE provider_name = ?", (provider_name,))
            conn.execute("DELETE FROM music_artist WHERE provider_name = ?", (provider_name,))
            conn.execute("DELETE FROM music_sync_run WHERE provider_name = ?", (provider_name,))
            conn.execute(
                "DELETE FROM music_provider_account WHERE provider_name = ?", (provider_name,)
            )
