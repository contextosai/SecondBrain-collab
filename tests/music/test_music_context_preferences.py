"""Music preference integration with shared context surfaces."""

from __future__ import annotations

from pathlib import Path

from brain.context_packs import ContextPackService
from brain.db.topology import StateDatabase, resolve_db_path
from brain.integrations.music.context import (
    load_music_context_preferences,
    music_preferences_from_profile,
)
from brain.integrations.music.store import MusicStore
from brain.state import EventLog


class _Result:
    source_path = "vault/music.md"
    anchor = "vault/music.md"
    content = "music context"
    score = 0.8
    source_type = "keyword"


class _Retriever:
    def search(self, query: str, top_k: int = 5):
        _ = (query, top_k)
        return [_Result()]


def _music_profile() -> dict:
    return {
        "top_genres": ["ambient", "classical", "piano", "lo-fi beats", "study"],
        "recent_vibe": "focused",
        "top_artists": [
            {"id": "a1", "name": "Nils Frahm"},
            {"id": "a2", "name": "Olafur Arnalds"},
            {"id": "a3", "name": "Brian Eno"},
        ],
        "saved_shows": [
            {"id": "s1", "name": "Song Exploder"},
            {"id": "s2", "name": "Switched on Pop"},
        ],
    }


def test_music_profile_summarizes_context_preferences() -> None:
    preferences = music_preferences_from_profile(_music_profile())

    assert (
        "Music preferences: top genres are ambient, classical, piano, lo-fi beats, study; "
        "recent vibe is 'focused'."
    ) in preferences
    assert "Frequently played artists: Nils Frahm, Olafur Arnalds, Brian Eno." in preferences
    assert "Podcast subscriptions: Song Exploder, Switched on Pop." in preferences


def test_music_preferences_load_from_runtime_db(test_env) -> None:
    db_path = Path(test_env["state"]) / "events.db"
    runtime_db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
    MusicStore(runtime_db_path).save_profile_snapshot("spotify", _music_profile())

    preferences = load_music_context_preferences(db_path)

    assert any("top genres are ambient" in preference for preference in preferences)
    assert any("Frequently played artists" in preference for preference in preferences)


def test_context_pack_service_includes_music_preferences(test_env) -> None:
    vault = Path(test_env["vault"])
    state = Path(test_env["state"])
    db_path = state / "events.db"
    (vault / "profile.md").write_text("- Prefer compact responses\n", encoding="utf-8")
    MusicStore(resolve_db_path(db_path, StateDatabase.RUNTIME)).save_profile_snapshot(
        "spotify",
        _music_profile(),
    )

    service = ContextPackService(
        db_path=db_path,
        state_dir=state,
        vault_path=vault,
        retriever=_Retriever(),
        event_log=EventLog(db_path),
    )

    pack = service.build("plan a focused writing block", top_k=3, persist=False, include_plan=False)

    assert "Prefer compact responses" in pack.preferences
    assert any("Music preferences: top genres are ambient" in pref for pref in pack.preferences)
    assert any("Podcast subscriptions: Song Exploder" in pref for pref in pack.preferences)
