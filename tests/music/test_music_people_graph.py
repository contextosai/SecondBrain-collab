"""Tests for the music ↔ people graph integration."""

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict
from unittest.mock import patch


from brain.graph.models import GraphNode
from brain.graph.people import (
    MUSIC_PROFILE_NODE_TYPE,
    PERSON_NODE_TYPE,
    PeopleGraphService,
)
from brain.integrations.music.models import (
    MusicArtist,
    MusicListeningEvent,
    MusicProfileSnapshot,
    MusicTrack,
    PodcastEpisode,
    PodcastShow,
)
from brain.integrations.music.store import MusicStore
from brain.integrations.music.sync import MusicSyncService


# ---------------------------------------------------------------------------
# Helpers — lightweight DB setup
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parents[2]
_KNOWLEDGE_SQL = (
    _REPO_ROOT / "brain" / "db" / "migrations" / "knowledge" / "001_baseline.sql"
).read_text()
_WORK_SQL = (_REPO_ROOT / "brain" / "db" / "migrations" / "work" / "001_baseline.sql").read_text()
_MUSIC_SQL = (
    _REPO_ROOT / "brain" / "db" / "migrations" / "runtime" / "003_music_tables.sql"
).read_text()
_PODCAST_SQL = (
    _REPO_ROOT / "brain" / "db" / "migrations" / "runtime" / "004_podcast_tables.sql"
).read_text()


def _init_knowledge_db(path: Path) -> Path:
    db = path / "knowledge.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(_KNOWLEDGE_SQL)
    conn.close()
    return db


def _init_work_db(path: Path) -> Path:
    db = path / "work.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(_WORK_SQL)
    conn.close()
    return db


def _init_music_db(path: Path) -> Path:
    db = path / "runtime.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(_MUSIC_SQL)
    conn.executescript(_PODCAST_SQL)
    conn.close()
    return db


def _make_pgs(tmp_path: Path) -> PeopleGraphService:
    """Create a PeopleGraphService backed by temp DBs, bypassing migrations."""
    knowledge_db = _init_knowledge_db(tmp_path)
    _init_work_db(tmp_path)

    pgs = PeopleGraphService.__new__(PeopleGraphService)
    pgs.db_path = knowledge_db
    pgs.work_db_path = tmp_path / "work.db"

    from brain.graph.store import ContextGraphStore

    store = ContextGraphStore.__new__(ContextGraphStore)
    store.db_path = knowledge_db
    store.ontology_service = None
    pgs.graph_store = store
    return pgs


def _make_music_store(tmp_path: Path) -> MusicStore:
    db = _init_music_db(tmp_path)
    store = MusicStore.__new__(MusicStore)
    store.db_path = db
    return store


def _insert_person(
    pgs: PeopleGraphService, name: str = "Test User", person_id: str = "person_test123"
) -> str:
    """Insert a person node directly into the graph."""
    pgs.graph_store.upsert_node(
        GraphNode(
            node_id=person_id,
            node_type=PERSON_NODE_TYPE,
            name=name,
            metadata={
                "display_name": name,
                "normalized_name": name.lower(),
                "emails": [],
                "emails_lower": [],
                "phones": [],
                "aliases": [],
                "provenance": [],
            },
        )
    )
    return person_id


def _sample_profile() -> Dict[str, Any]:
    return {
        "top_artists": [
            {"id": "a1", "name": "Radiohead", "genres": ["alternative rock", "art rock"]},
            {"id": "a2", "name": "Boards of Canada", "genres": ["ambient", "electronic"]},
        ],
        "top_tracks": [
            {"id": "t1", "name": "Everything In Its Right Place", "album": "Kid A"},
            {"id": "t2", "name": "Roygbiv", "album": "Music Has the Right to Children"},
        ],
        "recent_tracks": [
            {"id": "t3", "name": "Dayvan Cowboy"},
        ],
        "top_genres": ["alternative rock", "ambient", "electronic", "art rock", "idm"],
        "recent_vibe": "focused",
    }


def _artist(name="A", artist_id="a1", genres=()) -> MusicArtist:
    return MusicArtist(provider_name="spotify", artist_id=artist_id, name=name, genres=genres)


def _track(name="T", track_id="t1", artists=()) -> MusicTrack:
    return MusicTrack(
        provider_name="spotify", track_id=track_id, name=name, artists=artists or (_artist(),)
    )


def _event(track=None, event_id="e1") -> MusicListeningEvent:
    return MusicListeningEvent(
        event_id=event_id,
        provider_name="spotify",
        track=track or _track(),
        played_at="2026-03-29T12:00:00Z",
    )


# ---------------------------------------------------------------------------
# sync_from_music_profile tests
# ---------------------------------------------------------------------------


class TestSyncFromMusicProfile:
    def test_links_profile_to_person(self, tmp_path: Path):
        pgs = _make_pgs(tmp_path)
        pid = _insert_person(pgs)
        result = pgs.sync_from_music_profile(
            person_id=pid, provider_name="spotify", profile=_sample_profile()
        )
        assert result["linked"] is True
        assert result["person_id"] == pid
        assert result["provider_name"] == "spotify"
        assert "alternative rock" in result["top_genres"]
        assert result["recent_vibe"] == "focused"

    def test_creates_music_profile_node(self, tmp_path: Path):
        pgs = _make_pgs(tmp_path)
        pid = _insert_person(pgs)
        result = pgs.sync_from_music_profile(
            person_id=pid, provider_name="spotify", profile=_sample_profile()
        )
        node_id = result["music_node_id"]

        # Read back the node from the DB
        with sqlite3.connect(str(pgs.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT * FROM graph_nodes WHERE node_id = ?", (node_id,)).fetchone()
        assert row is not None
        assert row["node_type"] == MUSIC_PROFILE_NODE_TYPE
        meta = json.loads(row["metadata_json"])
        assert meta["provider_name"] == "spotify"
        assert "alternative rock" in meta["top_genres"]
        assert len(meta["top_artists"]) == 2

    def test_creates_listens_to_edge(self, tmp_path: Path):
        pgs = _make_pgs(tmp_path)
        pid = _insert_person(pgs)
        result = pgs.sync_from_music_profile(
            person_id=pid, provider_name="spotify", profile=_sample_profile()
        )
        music_node_id = result["music_node_id"]

        with sqlite3.connect(str(pgs.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            edges = conn.execute(
                "SELECT * FROM graph_edges WHERE edge_type = 'listens_to' AND from_node_id = ?",
                (pid,),
            ).fetchall()
        assert len(edges) == 1
        assert edges[0]["to_node_id"] == music_node_id

    def test_upsert_updates_existing_node(self, tmp_path: Path):
        pgs = _make_pgs(tmp_path)
        pid = _insert_person(pgs)

        # First sync
        pgs.sync_from_music_profile(
            person_id=pid, provider_name="spotify", profile=_sample_profile()
        )
        # Second sync with different vibe
        updated_profile = _sample_profile()
        updated_profile["recent_vibe"] = "chill"
        updated_profile["top_genres"] = ["chillout", "ambient"]
        result = pgs.sync_from_music_profile(
            person_id=pid, provider_name="spotify", profile=updated_profile
        )

        # Should update, not duplicate
        with sqlite3.connect(str(pgs.db_path)) as conn:
            count = conn.execute(
                "SELECT count(*) FROM graph_nodes WHERE node_type = ?", (MUSIC_PROFILE_NODE_TYPE,)
            ).fetchone()[0]
        assert count == 1

        meta = json.loads(
            sqlite3.connect(str(pgs.db_path))
            .execute(
                "SELECT metadata_json FROM graph_nodes WHERE node_id = ?",
                (result["music_node_id"],),
            )
            .fetchone()[0]
        )
        assert meta["recent_vibe"] == "chill"

    def test_missing_person_returns_not_linked(self, tmp_path: Path):
        pgs = _make_pgs(tmp_path)
        result = pgs.sync_from_music_profile(
            person_id="person_nonexistent", provider_name="spotify", profile=_sample_profile()
        )
        assert result["linked"] is False
        assert "not found" in result.get("error", "")

    def test_empty_profile_still_links(self, tmp_path: Path):
        pgs = _make_pgs(tmp_path)
        pid = _insert_person(pgs)
        result = pgs.sync_from_music_profile(person_id=pid, provider_name="spotify", profile={})
        assert result["linked"] is True
        assert result["top_genres"] == []
        assert result["recent_vibe"] == "mixed"

    def test_multiple_providers_create_separate_nodes(self, tmp_path: Path):
        pgs = _make_pgs(tmp_path)
        pid = _insert_person(pgs)
        r1 = pgs.sync_from_music_profile(
            person_id=pid, provider_name="spotify", profile=_sample_profile()
        )
        r2 = pgs.sync_from_music_profile(
            person_id=pid,
            provider_name="apple_music",
            profile={"top_genres": ["pop"], "recent_vibe": "upbeat"},
        )
        assert r1["music_node_id"] != r2["music_node_id"]

        with sqlite3.connect(str(pgs.db_path)) as conn:
            count = conn.execute(
                "SELECT count(*) FROM graph_nodes WHERE node_type = ?", (MUSIC_PROFILE_NODE_TYPE,)
            ).fetchone()[0]
        assert count == 2

    def test_edge_metadata_contains_genres_and_vibe(self, tmp_path: Path):
        pgs = _make_pgs(tmp_path)
        pid = _insert_person(pgs)
        pgs.sync_from_music_profile(
            person_id=pid, provider_name="spotify", profile=_sample_profile()
        )

        with sqlite3.connect(str(pgs.db_path)) as conn:
            row = conn.execute(
                "SELECT metadata_json FROM graph_edges WHERE edge_type = 'listens_to'"
            ).fetchone()
        meta = json.loads(row[0])
        assert meta["provider_name"] == "spotify"
        assert "alternative rock" in meta["top_genres"]
        assert meta["recent_vibe"] == "focused"


# ---------------------------------------------------------------------------
# Sync service → people graph integration tests
# ---------------------------------------------------------------------------


class _FakeProvider:
    @property
    def name(self):
        return "spotify"

    def is_connected(self):
        return True

    def get_current_config(self):
        return {}

    def fetch_top_artists(self, time_range="short_term", limit=50):
        return [_artist("Fake", f"a_{time_range}", ("pop",))]

    def fetch_top_tracks(self, time_range="short_term", limit=50):
        return [
            _track("Fake Track", f"t_{time_range}", artists=(_artist("Fake", f"a_{time_range}"),))
        ]

    def fetch_recent_listening(self, after_timestamp_ms=None):
        return [_event(_track("Recent", "t_recent"), event_id="e_recent")]

    def fetch_currently_playing(self):
        return None

    def fetch_saved_shows(self, limit=50):
        return [
            PodcastShow(provider_name="spotify", show_id="show_1", name="Fake Pod", publisher="Pub")
        ]

    def fetch_saved_episodes(self, limit=50):
        return [
            PodcastEpisode(
                provider_name="spotify", episode_id="ep_1", show_id="show_1", name="Fake Ep"
            )
        ]

    def derive_profile(self):
        return MusicProfileSnapshot(
            provider_name="spotify",
            top_artists=(_artist("Fake", "a_short_term", ("pop",)),),
            top_tracks=(_track("Fake Track", "t_short_term"),),
            recent_tracks=(_track("Recent", "t_recent"),),
            top_genres=("pop", "rock"),
            recent_vibe="upbeat",
            saved_shows=(
                PodcastShow(
                    provider_name="spotify", show_id="show_1", name="Fake Pod", publisher="Pub"
                ),
            ),
            recent_episodes=(
                PodcastEpisode(
                    provider_name="spotify", episode_id="ep_1", show_id="show_1", name="Fake Ep"
                ),
            ),
        )


class TestSyncServiceGraphBridge:
    def test_sync_links_to_graph_when_person_provided(self, tmp_path: Path):
        pgs = _make_pgs(tmp_path)
        pid = _insert_person(pgs)
        music_store = _make_music_store(tmp_path)
        music_store.upsert_provider_account("spotify", "connected", {})

        svc = MusicSyncService(music_store, person_id=pid, graph_db_path=pgs.db_path)

        # Patch at the source so the lazy import picks up our instance
        with patch("brain.graph.people.PeopleGraphService", return_value=pgs):
            result = svc.sync_provider(_FakeProvider())

        assert result["status"] == "success"
        assert result["stats"].get("people_graph_linked") is True

    def test_sync_without_person_skips_graph(self, tmp_path: Path):
        music_store = _make_music_store(tmp_path)
        music_store.upsert_provider_account("spotify", "connected", {})
        svc = MusicSyncService(music_store)
        result = svc.sync_provider(_FakeProvider())
        assert result["status"] == "success"
        assert "people_graph_linked" not in result["stats"]

    def test_sync_graph_failure_does_not_break_sync(self, tmp_path: Path):
        music_store = _make_music_store(tmp_path)
        music_store.upsert_provider_account("spotify", "connected", {})

        svc = MusicSyncService(
            music_store, person_id="person_xyz", graph_db_path=tmp_path / "nonexistent.db"
        )

        with patch("brain.graph.people.PeopleGraphService", side_effect=Exception("DB missing")):
            result = svc.sync_provider(_FakeProvider())

        # Sync itself should still succeed even if graph bridge fails
        assert result["status"] == "success"
        assert result["stats"].get("people_graph_linked") is None


# ---------------------------------------------------------------------------
# Neighbors / traversal tests
# ---------------------------------------------------------------------------


class TestMusicProfileNeighbors:
    def test_person_neighbors_includes_music_profile(self, tmp_path: Path):
        pgs = _make_pgs(tmp_path)
        pid = _insert_person(pgs)
        pgs.sync_from_music_profile(
            person_id=pid, provider_name="spotify", profile=_sample_profile()
        )

        # Query neighbors for the person
        with sqlite3.connect(str(pgs.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            neighbors = conn.execute(
                """
                SELECT n.node_id, n.node_type, n.name
                FROM graph_edges e
                JOIN graph_nodes n ON n.node_id = e.to_node_id
                WHERE e.from_node_id = ? AND e.edge_type = 'listens_to'
                """,
                (pid,),
            ).fetchall()
        assert len(neighbors) == 1
        assert neighbors[0]["node_type"] == MUSIC_PROFILE_NODE_TYPE

    def test_music_node_metadata_has_artists_and_tracks(self, tmp_path: Path):
        pgs = _make_pgs(tmp_path)
        pid = _insert_person(pgs)
        result = pgs.sync_from_music_profile(
            person_id=pid, provider_name="spotify", profile=_sample_profile()
        )

        with sqlite3.connect(str(pgs.db_path)) as conn:
            row = conn.execute(
                "SELECT metadata_json FROM graph_nodes WHERE node_id = ?",
                (result["music_node_id"],),
            ).fetchone()
        meta = json.loads(row[0])
        assert meta["top_artists"][0]["name"] == "Radiohead"
        assert meta["top_tracks"][0]["name"] == "Everything In Its Right Place"
        assert meta["synced_at"] is not None
