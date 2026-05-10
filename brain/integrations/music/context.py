"""Context-pack summaries for local music profiles."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.db import get_connection


def music_preferences_from_profile(
    profile: dict[str, Any],
    *,
    max_genres: int = 5,
    max_artists: int = 3,
    max_shows: int = 5,
) -> list[str]:
    """Convert a derived music profile snapshot into concise preference lines."""
    preferences: list[str] = []

    genres = _string_values(profile.get("top_genres"), limit=max_genres)
    vibe = str(profile.get("recent_vibe") or "").strip()
    if genres:
        genre_text = ", ".join(genres)
        if vibe and vibe.lower() != "mixed":
            preferences.append(
                f"Music preferences: top genres are {genre_text}; recent vibe is '{vibe}'."
            )
        else:
            preferences.append(f"Music preferences: top genres are {genre_text}.")
    elif vibe and vibe.lower() != "mixed":
        preferences.append(f"Music preferences: recent vibe is '{vibe}'.")

    artists = _named_items(profile.get("top_artists"), limit=max_artists)
    if artists:
        preferences.append(f"Frequently played artists: {', '.join(artists)}.")

    shows = _named_items(profile.get("saved_shows"), limit=max_shows)
    if shows:
        preferences.append(f"Podcast subscriptions: {', '.join(shows)}.")

    return list(dict.fromkeys(preferences))


def load_music_context_preferences(
    db_path: str | Path | None = None,
    *,
    provider_name: str = "spotify",
) -> list[str]:
    """Load concise music preferences from the latest local profile snapshot."""
    runtime_db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
    if str(runtime_db_path) != ":memory:" and not runtime_db_path.exists():
        return []

    try:
        with get_connection(runtime_db_path) as conn:
            row = conn.execute(
                """
                SELECT profile_json
                FROM music_profile_snapshot
                WHERE provider_name = ?
                ORDER BY snapshot_date DESC, created_at DESC
                LIMIT 1
                """,
                (provider_name,),
            ).fetchone()
    except sqlite3.Error:
        return []

    if not row or not row[0]:
        return []

    try:
        profile = json.loads(row[0])
    except (TypeError, ValueError):
        return []
    if not isinstance(profile, dict):
        return []
    return music_preferences_from_profile(profile)


def _string_values(value: Any, *, limit: int) -> list[str]:
    if not isinstance(value, list | tuple):
        return []
    values: list[str] = []
    for item in value:
        text = str(item).strip()
        if text:
            values.append(text)
        if len(values) >= limit:
            break
    return values


def _named_items(value: Any, *, limit: int) -> list[str]:
    if not isinstance(value, list | tuple):
        return []
    names: list[str] = []
    for item in value:
        if isinstance(item, dict):
            text = str(item.get("name") or "").strip()
        else:
            text = str(item).strip()
        if text:
            names.append(text)
        if len(names) >= limit:
            break
    return names
