"""Tests for the local-first music integration: store, sync, recommend, CLI."""

import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest

from brain.integrations.music.models import (
    MusicArtist,
    MusicListeningEvent,
    MusicProfileSnapshot,
    MusicTrack,
    PodcastEpisode,
    PodcastShow,
)
from brain.integrations.music.recommend import (
    MOOD_GENRE_MAP,
    MusicRecommender,
    detect_vibe,
)
from brain.integrations.music.store import MusicStore
from brain.integrations.music.sync import MusicSyncService, TIME_RANGES


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "brain" / "db" / "migrations" / "runtime"
_SCHEMA_SQL = _MIGRATIONS_DIR / "003_music_tables.sql"
_PODCAST_SQL = _MIGRATIONS_DIR / "004_podcast_tables.sql"


def _make_store(tmp_path: Path) -> MusicStore:
    """Create a MusicStore backed by a temp SQLite DB with the music schema."""
    db = tmp_path / "music_test.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(_SCHEMA_SQL.read_text())
    conn.executescript(_PODCAST_SQL.read_text())
    conn.close()
    store = MusicStore.__new__(MusicStore)
    store.db_path = db
    return store


def _artist(name: str = "Artist A", artist_id: str = "a1", genres: tuple = ()) -> MusicArtist:
    return MusicArtist(provider_name="spotify", artist_id=artist_id, name=name, genres=genres)


def _track(
    name: str = "Track 1",
    track_id: str = "t1",
    artists: tuple = (),
    album_name: str = "Album X",
    uri: str = "spotify:track:t1",
) -> MusicTrack:
    return MusicTrack(
        provider_name="spotify",
        track_id=track_id,
        name=name,
        artists=artists or (_artist(),),
        album_name=album_name,
        uri=uri,
    )


def _event(
    track: Optional[MusicTrack] = None,
    event_id: str = "e1",
    played_at: str = "2026-03-29T10:00:00Z",
) -> MusicListeningEvent:
    return MusicListeningEvent(
        event_id=event_id,
        provider_name="spotify",
        track=track or _track(),
        played_at=played_at,
    )


# ---------------------------------------------------------------------------
# Store tests
# ---------------------------------------------------------------------------


class TestMusicStore:
    def test_upsert_and_get_provider_account(self, tmp_path: Path):
        store = _make_store(tmp_path)
        store.upsert_provider_account("spotify", "connected", {"client_id": "abc"})
        account = store.get_provider_account("spotify")
        assert account is not None
        assert account["provider_name"] == "spotify"
        assert account["status"] == "connected"
        assert account["config"]["client_id"] == "abc"
        assert account["created_at"] is not None
        assert account["updated_at"] is not None

    def test_get_provider_account_missing(self, tmp_path: Path):
        store = _make_store(tmp_path)
        assert store.get_provider_account("spotify") is None

    def test_list_connected_providers(self, tmp_path: Path):
        store = _make_store(tmp_path)
        assert store.list_connected_providers() == []
        store.upsert_provider_account("spotify", "connected", {"k": "v"})
        providers = store.list_connected_providers()
        assert len(providers) == 1
        assert providers[0]["provider_name"] == "spotify"

    def test_list_connected_excludes_disconnected(self, tmp_path: Path):
        store = _make_store(tmp_path)
        store.upsert_provider_account("spotify", "disconnected", {})
        assert store.list_connected_providers() == []

    def test_upsert_artist_and_track(self, tmp_path: Path):
        store = _make_store(tmp_path)
        artist = _artist("Beatles", "a_beatles", ("rock", "pop"))
        track = _track("Hey Jude", "t_hey", artists=(artist,), album_name="1")
        store.upsert_track(track)
        loaded = store.get_track("spotify", "t_hey")
        assert loaded is not None
        assert loaded.name == "Hey Jude"
        assert loaded.album_name == "1"
        assert len(loaded.artists) == 1
        assert loaded.artists[0].name == "Beatles"
        assert "rock" in loaded.artists[0].genres

    def test_get_track_missing(self, tmp_path: Path):
        store = _make_store(tmp_path)
        assert store.get_track("spotify", "nope") is None

    def test_insert_and_get_listening_events(self, tmp_path: Path):
        store = _make_store(tmp_path)
        track = _track()
        store.upsert_track(track)
        ev = _event(track)
        store.insert_listening_events([ev])
        events = store.get_recent_listening("spotify", limit=10)
        assert len(events) == 1
        assert events[0].event_id == "e1"

    def test_insert_listening_events_dedup(self, tmp_path: Path):
        store = _make_store(tmp_path)
        track = _track()
        store.upsert_track(track)
        ev = _event(track)
        store.insert_listening_events([ev])
        store.insert_listening_events([ev])  # duplicate
        events = store.get_recent_listening("spotify")
        assert len(events) == 1

    def test_save_and_get_profile_snapshot(self, tmp_path: Path):
        store = _make_store(tmp_path)
        profile = {"top_genres": ["rock", "pop"], "recent_vibe": "upbeat"}
        store.save_profile_snapshot("spotify", profile)
        loaded = store.get_latest_profile_snapshot("spotify")
        assert loaded == profile

    def test_profile_snapshot_latest_wins(self, tmp_path: Path):
        store = _make_store(tmp_path)
        store.save_profile_snapshot("spotify", {"v": 1})
        store.save_profile_snapshot("spotify", {"v": 2})
        loaded = store.get_latest_profile_snapshot("spotify")
        assert loaded["v"] == 2

    def test_record_sync_run(self, tmp_path: Path):
        store = _make_store(tmp_path)
        store.upsert_provider_account("spotify", "connected", {})
        run_id = store.record_sync_run("spotify", "success", {"artists": 10})
        assert run_id.startswith("sync_")
        # Should update last_sync_at
        account = store.get_provider_account("spotify")
        assert account["last_sync_at"] is not None

    def test_record_sync_run_error_no_last_sync(self, tmp_path: Path):
        store = _make_store(tmp_path)
        store.upsert_provider_account("spotify", "connected", {})
        store.record_sync_run("spotify", "error", error="timeout")
        account = store.get_provider_account("spotify")
        assert account["last_sync_at"] is None

    def test_purge_provider_data(self, tmp_path: Path):
        store = _make_store(tmp_path)
        store.upsert_provider_account("spotify", "connected", {})
        track = _track()
        store.upsert_track(track)
        store.insert_listening_events([_event(track)])
        store.save_profile_snapshot("spotify", {"v": 1})
        store.purge_provider_data("spotify")
        assert store.get_provider_account("spotify") is None
        assert store.get_track("spotify", "t1") is None
        assert store.get_latest_profile_snapshot("spotify") is None

    def test_save_top_item_snapshots(self, tmp_path: Path):
        store = _make_store(tmp_path)
        store.save_top_item_snapshots("spotify", "track", "short_term", ["t1", "t2", "t3"])
        with sqlite3.connect(str(store.db_path)) as conn:
            count = conn.execute("SELECT count(*) FROM music_top_item_snapshot").fetchone()[0]
        assert count == 3


# ---------------------------------------------------------------------------
# Vibe / mood detection tests
# ---------------------------------------------------------------------------


class TestVibeDetection:
    def test_chill_genres(self):
        assert detect_vibe(["sleep", "ambient", "chillout"]) == "chill"

    def test_high_energy_genres(self):
        assert detect_vibe(["edm", "workout", "techno"]) == "high-energy"

    def test_melancholic_genres(self):
        assert detect_vibe(["sad", "emo", "blues"]) == "melancholic"

    def test_upbeat_genres(self):
        assert detect_vibe(["pop", "funk", "disco"]) == "upbeat"

    def test_focused_genres(self):
        assert detect_vibe(["classical", "instrumental", "piano"]) == "focused"

    def test_mixed_fallback(self):
        assert detect_vibe(["unknown_genre_xyz"]) == "mixed"

    def test_empty_genres(self):
        assert detect_vibe([]) == "mixed"

    def test_mood_genre_map_keys(self):
        expected = {"focus", "chill", "energy", "happy", "sad", "workout", "party", "sleep"}
        assert set(MOOD_GENRE_MAP.keys()) == expected


# ---------------------------------------------------------------------------
# Recommender tests
# ---------------------------------------------------------------------------


class TestMusicRecommender:
    def _store_with_profile(
        self, tmp_path: Path, top_tracks=None, recent_tracks=None, top_genres=None
    ) -> MusicStore:
        store = _make_store(tmp_path)
        # Insert tracks so get_track works
        artists = (_artist("Pop Star", "a_pop", ("pop", "dance pop")),)
        for tid in ["t1", "t2", "t3"]:
            store.upsert_track(_track(f"Track {tid}", tid, artists=artists))
        profile = {
            "top_tracks": top_tracks
            if top_tracks is not None
            else [{"id": "t1", "name": "Track t1"}, {"id": "t2", "name": "Track t2"}],
            "recent_tracks": recent_tracks
            if recent_tracks is not None
            else [{"id": "t3", "name": "Track t3"}],
            "top_genres": top_genres if top_genres is not None else ["pop", "dance pop", "indie"],
            "recent_vibe": "upbeat",
        }
        store.save_profile_snapshot("spotify", profile)
        return store

    def test_no_profile_returns_empty(self, tmp_path: Path):
        store = _make_store(tmp_path)
        rec = MusicRecommender(store)
        result = rec.recommend("spotify")
        assert result.track is None
        assert "sync" in result.rationale.lower()

    def test_basic_recommendation(self, tmp_path: Path):
        store = self._store_with_profile(tmp_path)
        rec = MusicRecommender(store)
        result = rec.recommend("spotify")
        assert result.track is not None
        assert result.vibe == "upbeat"
        assert len(result.candidates) > 0

    def test_mood_filtering_happy(self, tmp_path: Path):
        store = self._store_with_profile(tmp_path, top_genres=["pop", "funk", "disco"])
        rec = MusicRecommender(store)
        result = rec.recommend("spotify", mood="happy")
        assert result.track is not None
        assert result.vibe == "happy"
        assert "happy" in result.rationale.lower()

    def test_mood_filtering_unknown_mood(self, tmp_path: Path):
        store = self._store_with_profile(tmp_path)
        rec = MusicRecommender(store)
        result = rec.recommend("spotify", mood="xyznonexistent")
        assert result.track is not None
        assert "isn't a recognized mood" in result.rationale

    def test_fallback_to_recent_tracks(self, tmp_path: Path):
        """When all top tracks are recently played, fall back to recent_tracks."""
        store = _make_store(tmp_path)
        artists = (_artist(),)
        for tid in ["t1", "t2", "t3"]:
            store.upsert_track(_track(f"Track {tid}", tid, artists=artists))

        # Make t1 and t2 recently played
        store.insert_listening_events(
            [
                _event(_track("Track t1", "t1", artists=artists), event_id="e1"),
                _event(_track("Track t2", "t2", artists=artists), event_id="e2"),
            ]
        )
        profile = {
            "top_tracks": [{"id": "t1", "name": "T1"}, {"id": "t2", "name": "T2"}],
            "recent_tracks": [{"id": "t3", "name": "T3"}],
            "top_genres": ["rock"],
            "recent_vibe": "mixed",
        }
        store.save_profile_snapshot("spotify", profile)
        rec = MusicRecommender(store)
        result = rec.recommend("spotify")
        # Should get t3 (the non-recently-played one or fallback)
        assert result.track is not None

    def test_no_candidates_returns_empty(self, tmp_path: Path):
        store = _make_store(tmp_path)
        profile = {
            "top_tracks": [{"id": "missing1", "name": "?"}],
            "recent_tracks": [],
            "top_genres": [],
            "recent_vibe": "mixed",
        }
        store.save_profile_snapshot("spotify", profile)
        rec = MusicRecommender(store)
        result = rec.recommend("spotify")
        assert result.track is None

    def test_empty_top_genres_uses_track_or_profile_fallback(self, tmp_path: Path):
        store = self._store_with_profile(tmp_path, top_genres=[])
        rec = MusicRecommender(store)
        result = rec.recommend("spotify", mood="focus")
        assert result.track is not None
        assert "top genres ()" not in result.rationale
        assert (
            "strongest match" in result.rationale.lower()
            or "artist profile" in result.rationale.lower()
        )


# ---------------------------------------------------------------------------
# Sync service tests
# ---------------------------------------------------------------------------


class _FakeProvider:
    """Fake provider implementing the MusicProvider protocol."""

    def __init__(self, connected: bool = True):
        self._connected = connected

    @property
    def name(self) -> str:
        return "spotify"

    def is_connected(self) -> bool:
        return self._connected

    def get_auth_url(self) -> str:
        return "https://fake"

    def set_tokens(self, tokens: Dict[str, Any]) -> None:
        pass

    def get_current_config(self) -> Dict[str, Any]:
        return {}

    def fetch_top_artists(
        self, time_range: str = "short_term", limit: int = 50
    ) -> List[MusicArtist]:
        return [_artist("Fake Artist", f"a_{time_range}", ("pop",))]

    def fetch_top_tracks(self, time_range: str = "short_term", limit: int = 50) -> List[MusicTrack]:
        return [
            _track("Fake Track", f"t_{time_range}", artists=(_artist("Fake", f"a_{time_range}"),))
        ]

    def fetch_recent_listening(
        self, after_timestamp_ms: Optional[int] = None
    ) -> List[MusicListeningEvent]:
        t = _track("Recent", "t_recent")
        return [_event(t, event_id="e_recent")]

    def fetch_currently_playing(self) -> Optional[MusicListeningEvent]:
        return None

    def fetch_saved_shows(self, limit: int = 50) -> List[PodcastShow]:
        return [
            PodcastShow(
                provider_name="spotify",
                show_id="show_1",
                name="Fake Podcast",
                publisher="Fake Publisher",
                total_episodes=100,
            ),
        ]

    def fetch_saved_episodes(self, limit: int = 50) -> List[PodcastEpisode]:
        return [
            PodcastEpisode(
                provider_name="spotify",
                episode_id="ep_1",
                show_id="show_1",
                name="Fake Episode",
                release_date="2026-03-28",
                duration_ms=1800000,
            ),
        ]

    def derive_profile(self) -> MusicProfileSnapshot:
        return MusicProfileSnapshot(
            provider_name="spotify",
            top_artists=(_artist("Fake", "a_short_term", ("pop",)),),
            top_tracks=(_track("Fake Track", "t_short_term"),),
            recent_tracks=(_track("Recent", "t_recent"),),
            top_genres=("pop", "rock"),
            recent_vibe="upbeat",
            saved_shows=(
                PodcastShow(
                    provider_name="spotify",
                    show_id="show_1",
                    name="Fake Podcast",
                    publisher="Fake Publisher",
                ),
            ),
            recent_episodes=(
                PodcastEpisode(
                    provider_name="spotify",
                    episode_id="ep_1",
                    show_id="show_1",
                    name="Fake Episode",
                ),
            ),
        )


class TestMusicSyncService:
    def test_sync_disconnected_provider(self, tmp_path: Path):
        store = _make_store(tmp_path)
        svc = MusicSyncService(store)
        result = svc.sync_provider(_FakeProvider(connected=False))
        assert result["status"] == "error"
        assert "not connected" in result["message"]

    def test_sync_success(self, tmp_path: Path):
        store = _make_store(tmp_path)
        store.upsert_provider_account("spotify", "connected", {})
        svc = MusicSyncService(store)
        result = svc.sync_provider(_FakeProvider())
        assert result["status"] == "success"
        stats = result["stats"]
        # 1 artist per time range * 3 ranges = 3
        assert stats["top_artists_fetched"] == 3
        assert stats["top_tracks_fetched"] == 3
        assert stats["recent_events_fetched"] == 1
        assert stats["profile_derived"] is True
        assert set(stats["time_ranges_synced"]) == set(TIME_RANGES)

    def test_sync_records_run(self, tmp_path: Path):
        store = _make_store(tmp_path)
        store.upsert_provider_account("spotify", "connected", {})
        svc = MusicSyncService(store)
        svc.sync_provider(_FakeProvider())
        # last_sync_at should be populated
        account = store.get_provider_account("spotify")
        assert account["last_sync_at"] is not None

    def test_sync_stores_profile(self, tmp_path: Path):
        store = _make_store(tmp_path)
        store.upsert_provider_account("spotify", "connected", {})
        svc = MusicSyncService(store)
        svc.sync_provider(_FakeProvider())
        profile = store.get_latest_profile_snapshot("spotify")
        assert profile is not None
        assert "pop" in profile["top_genres"]

    def test_sync_error_handling(self, tmp_path: Path):
        store = _make_store(tmp_path)
        store.upsert_provider_account("spotify", "connected", {})
        provider = _FakeProvider()
        provider.fetch_top_artists = MagicMock(side_effect=RuntimeError("API down"))
        svc = MusicSyncService(store)
        result = svc.sync_provider(provider)
        assert result["status"] == "error"
        assert "API down" in result["message"]


# ---------------------------------------------------------------------------
# Spotify provider unit tests (no network)
# ---------------------------------------------------------------------------


class TestSpotifyProvider:
    def test_is_connected_with_refresh_token(self):
        from brain.integrations.music.providers.spotify import SpotifyProvider

        sp = SpotifyProvider({"refresh_token": "tok123"})
        assert sp.is_connected() is True

    def test_is_connected_without_token(self):
        from brain.integrations.music.providers.spotify import SpotifyProvider

        sp = SpotifyProvider({})
        assert sp.is_connected() is False

    def test_name(self):
        from brain.integrations.music.providers.spotify import SpotifyProvider

        sp = SpotifyProvider({})
        assert sp.name == "spotify"

    def test_get_auth_url(self):
        from brain.integrations.music.providers.spotify import SpotifyProvider

        sp = SpotifyProvider({"client_id": "cid", "redirect_uri": "http://localhost/cb"})
        url = sp.get_auth_url()
        assert "accounts.spotify.com/authorize" in url
        assert "cid" in url
        assert "user-top-read" in url

    def test_get_current_config(self):
        from brain.integrations.music.providers.spotify import SpotifyProvider

        sp = SpotifyProvider(
            {"client_id": "c", "client_secret": "s", "access_token": "at", "refresh_token": "rt"}
        )
        config = sp.get_current_config()
        assert config["client_id"] == "c"
        assert config["access_token"] == "at"
        assert config["refresh_token"] == "rt"

    def test_set_tokens(self):
        from brain.integrations.music.providers.spotify import SpotifyProvider

        sp = SpotifyProvider({})
        sp.set_tokens({"access_token": "new_at", "refresh_token": "new_rt", "expires_in": 3600})
        config = sp.get_current_config()
        assert config["access_token"] == "new_at"
        assert config["refresh_token"] == "new_rt"

    def test_parse_artist(self):
        from brain.integrations.music.providers.spotify import SpotifyProvider

        sp = SpotifyProvider({})
        artist = sp._parse_artist(
            {
                "id": "a1",
                "name": "Test",
                "genres": ["rock"],
                "popularity": 80,
                "uri": "spotify:artist:a1",
            }
        )
        assert artist.name == "Test"
        assert "rock" in artist.genres
        assert artist.uri == "spotify:artist:a1"

    def test_parse_track(self):
        from brain.integrations.music.providers.spotify import SpotifyProvider

        sp = SpotifyProvider({})
        track = sp._parse_track(
            {
                "id": "t1",
                "name": "Song",
                "duration_ms": 200000,
                "uri": "spotify:track:t1",
                "artists": [{"id": "a1", "name": "A", "genres": []}],
                "album": {"name": "Album"},
                "popularity": 70,
                "explicit": False,
            }
        )
        assert track.name == "Song"
        assert track.album_name == "Album"
        assert len(track.artists) == 1


# ---------------------------------------------------------------------------
# CLI tests (invoke via typer.testing)
# ---------------------------------------------------------------------------


class TestMusicCLI:
    @pytest.fixture
    def store(self, tmp_path: Path):
        return _make_store(tmp_path)

    def test_status_no_providers(self, store, capsys):
        with patch("brain.cli.music._get_store", return_value=store):
            from brain.cli.music import status

            status()
            # Should not raise

    def test_recommend_no_profile(self, store):
        with patch("brain.cli.music._get_store", return_value=store):
            from brain.cli.music import recommend_track

            # Should print warning, not crash
            recommend_track(mood=None, provider="spotify")

    def test_history_no_events(self, store):
        with patch("brain.cli.music._get_store", return_value=store):
            from brain.cli.music import history

            history(provider="spotify", limit=10)

    def test_top_no_profile(self, store):
        with patch("brain.cli.music._get_store", return_value=store):
            from brain.cli.music import top_items

            top_items(kind="tracks", provider="spotify", limit=5)

    def test_debug_profile_no_data(self, store):
        with patch("brain.cli.music._get_store", return_value=store):
            from brain.cli.music import debug_profile

            debug_profile(provider="spotify")

    def test_podcasts_no_data(self, store):
        with patch("brain.cli.music._get_store", return_value=store):
            from brain.cli.music import podcasts

            podcasts(provider="spotify", limit=10)


# ---------------------------------------------------------------------------
# Podcast store tests
# ---------------------------------------------------------------------------


def _show(
    name: str = "Test Podcast", show_id: str = "s1", publisher: str = "Publisher"
) -> PodcastShow:
    return PodcastShow(
        provider_name="spotify", show_id=show_id, name=name, publisher=publisher, total_episodes=50
    )


def _episode(name: str = "Ep 1", episode_id: str = "ep1", show_id: str = "s1") -> PodcastEpisode:
    return PodcastEpisode(
        provider_name="spotify",
        episode_id=episode_id,
        show_id=show_id,
        name=name,
        duration_ms=1800000,
        release_date="2026-03-28",
    )


class TestPodcastStore:
    def test_upsert_and_get_shows(self, tmp_path: Path):
        store = _make_store(tmp_path)
        store.upsert_show(_show("Pod A", "s1"))
        store.upsert_show(_show("Pod B", "s2"))
        shows = store.get_saved_shows("spotify")
        assert len(shows) == 2
        names = {s.name for s in shows}
        assert "Pod A" in names
        assert "Pod B" in names

    def test_upsert_show_updates(self, tmp_path: Path):
        store = _make_store(tmp_path)
        store.upsert_show(_show("Old Name", "s1"))
        store.upsert_show(_show("New Name", "s1"))
        shows = store.get_saved_shows("spotify")
        assert len(shows) == 1
        assert shows[0].name == "New Name"

    def test_upsert_and_get_episodes(self, tmp_path: Path):
        store = _make_store(tmp_path)
        store.upsert_show(_show())
        store.upsert_episode(_episode("Ep 1", "ep1"))
        store.upsert_episode(_episode("Ep 2", "ep2"))
        episodes = store.get_recent_episodes("spotify", limit=10)
        assert len(episodes) == 2

    def test_upsert_episode_updates(self, tmp_path: Path):
        store = _make_store(tmp_path)
        store.upsert_show(_show())
        store.upsert_episode(_episode("Old Title", "ep1"))
        store.upsert_episode(_episode("New Title", "ep1"))
        episodes = store.get_recent_episodes("spotify")
        assert len(episodes) == 1
        assert episodes[0].name == "New Title"

    def test_get_shows_empty(self, tmp_path: Path):
        store = _make_store(tmp_path)
        assert store.get_saved_shows("spotify") == []

    def test_get_episodes_empty(self, tmp_path: Path):
        store = _make_store(tmp_path)
        assert store.get_recent_episodes("spotify") == []

    def test_purge_removes_podcasts(self, tmp_path: Path):
        store = _make_store(tmp_path)
        store.upsert_provider_account("spotify", "connected", {})
        store.upsert_show(_show())
        store.upsert_episode(_episode())
        store.purge_provider_data("spotify")
        assert store.get_saved_shows("spotify") == []
        assert store.get_recent_episodes("spotify") == []


class TestSyncServicePodcasts:
    def test_sync_fetches_podcasts(self, tmp_path: Path):
        store = _make_store(tmp_path)
        store.upsert_provider_account("spotify", "connected", {})
        svc = MusicSyncService(store)
        result = svc.sync_provider(_FakeProvider())
        assert result["status"] == "success"
        assert result["stats"]["saved_shows_fetched"] == 1
        assert result["stats"]["saved_episodes_fetched"] == 1
        # Verify persisted
        shows = store.get_saved_shows("spotify")
        assert len(shows) == 1
        assert shows[0].name == "Fake Podcast"

    def test_sync_profile_includes_podcasts(self, tmp_path: Path):
        store = _make_store(tmp_path)
        store.upsert_provider_account("spotify", "connected", {})
        svc = MusicSyncService(store)
        svc.sync_provider(_FakeProvider())
        profile = store.get_latest_profile_snapshot("spotify")
        assert len(profile.get("saved_shows", [])) == 1
        assert len(profile.get("recent_episodes", [])) == 1


class TestSpotifyProviderPodcastParsing:
    def test_parse_show(self):
        from brain.integrations.music.providers.spotify import SpotifyProvider

        sp = SpotifyProvider({})
        show = sp._parse_show(
            {
                "id": "s1",
                "name": "My Show",
                "publisher": "Pub",
                "uri": "spotify:show:s1",
                "total_episodes": 42,
                "description": "A great show",
                "languages": ["en"],
            }
        )
        assert show.name == "My Show"
        assert show.publisher == "Pub"
        assert show.total_episodes == 42

    def test_parse_episode(self):
        from brain.integrations.music.providers.spotify import SpotifyProvider

        sp = SpotifyProvider({})
        ep = sp._parse_episode(
            {
                "id": "ep1",
                "name": "Episode One",
                "duration_ms": 3600000,
                "release_date": "2026-03-01",
                "uri": "spotify:episode:ep1",
                "show": {"id": "s1"},
            }
        )
        assert ep.name == "Episode One"
        assert ep.show_id == "s1"
        assert ep.duration_ms == 3600000

    def test_auth_url_includes_library_scope(self):
        from brain.integrations.music.providers.spotify import SpotifyProvider

        sp = SpotifyProvider({"client_id": "cid"})
        url = sp.get_auth_url()
        assert "user-library-read" in url
