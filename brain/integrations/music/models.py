"""Music integrations for preferences and listening history."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Protocol


@dataclass(frozen=True)
class MusicArtist:
    provider_name: str
    artist_id: str
    name: str
    uri: Optional[str] = None
    genres: tuple[str, ...] = ()
    metadata: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class MusicTrack:
    provider_name: str
    track_id: str
    name: str
    uri: Optional[str] = None
    duration_ms: Optional[int] = None
    album_name: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    artists: tuple[MusicArtist, ...] = ()


@dataclass(frozen=True)
class MusicListeningEvent:
    event_id: str
    provider_name: str
    track: MusicTrack
    played_at: str
    context_type: Optional[str] = None
    context_uri: Optional[str] = None
    duration_played_ms: Optional[int] = None


@dataclass(frozen=True)
class MusicProfileSnapshot:
    provider_name: str
    top_artists: tuple[MusicArtist, ...] = ()
    top_tracks: tuple[MusicTrack, ...] = ()
    recent_tracks: tuple[MusicTrack, ...] = ()
    top_genres: tuple[str, ...] = ()
    recent_vibe: Optional[str] = None
    saved_shows: tuple[PodcastShow, ...] = ()
    recent_episodes: tuple[PodcastEpisode, ...] = ()


@dataclass(frozen=True)
class PodcastShow:
    provider_name: str
    show_id: str
    name: str
    publisher: Optional[str] = None
    uri: Optional[str] = None
    description: Optional[str] = None
    total_episodes: Optional[int] = None
    metadata: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class PodcastEpisode:
    provider_name: str
    episode_id: str
    show_id: str
    name: str
    uri: Optional[str] = None
    duration_ms: Optional[int] = None
    release_date: Optional[str] = None
    description: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None


class MusicProvider(Protocol):
    @property
    def name(self) -> str: ...

    def is_connected(self) -> bool: ...

    def get_auth_url(self) -> str: ...

    def set_tokens(self, tokens: Dict[str, Any]) -> None: ...

    def fetch_top_artists(
        self, time_range: str = "short_term", limit: int = 50
    ) -> List[MusicArtist]: ...

    def fetch_top_tracks(
        self, time_range: str = "short_term", limit: int = 50
    ) -> List[MusicTrack]: ...

    def fetch_recent_listening(
        self, after_timestamp_ms: Optional[int] = None
    ) -> List[MusicListeningEvent]: ...

    def fetch_currently_playing(self) -> Optional[MusicListeningEvent]: ...

    def fetch_saved_shows(self, limit: int = 50) -> List[PodcastShow]: ...

    def fetch_saved_episodes(self, limit: int = 50) -> List[PodcastEpisode]: ...

    def derive_profile(self) -> MusicProfileSnapshot: ...
