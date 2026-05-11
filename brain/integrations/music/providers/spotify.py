"""Spotify music integration provider."""

import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from brain.integrations.music.models import (
    MusicArtist,
    MusicListeningEvent,
    MusicProfileSnapshot,
    MusicProvider,
    MusicTrack,
    PodcastEpisode,
    PodcastShow,
)


class SpotifyProvider(MusicProvider):
    def __init__(self, config: Dict[str, Any]):
        self._config = config
        self._client_id = config.get("client_id")
        self._client_secret = config.get("client_secret")
        self._redirect_uri = config.get("redirect_uri", "http://127.0.0.1:8080/callback")

        # Tokens
        self._access_token = config.get("access_token")
        self._refresh_token = config.get("refresh_token")
        self._expires_at = config.get("expires_at", 0)

    @property
    def name(self) -> str:
        return "spotify"

    def is_connected(self) -> bool:
        return bool(self._refresh_token)

    def get_auth_url(self) -> str:
        scopes = [
            "user-read-private",
            "user-top-read",
            "user-read-recently-played",
            "user-read-currently-playing",
            "user-read-playback-state",
            "user-library-read",
        ]
        params = {
            "client_id": self._client_id,
            "response_type": "code",
            "redirect_uri": self._redirect_uri,
            "scope": " ".join(scopes),
            "show_dialog": "true",
        }
        return f"https://accounts.spotify.com/authorize?{urllib.parse.urlencode(params)}"

    def exchange_code(self, code: str) -> Dict[str, Any]:
        data = urllib.parse.urlencode(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self._redirect_uri,
            }
        ).encode("ascii")
        return self._request_token(data)

    def set_tokens(self, tokens: Dict[str, Any]) -> None:
        self._access_token = tokens.get("access_token")
        if "refresh_token" in tokens:
            self._refresh_token = tokens["refresh_token"]
        self._expires_at = time.time() + tokens.get("expires_in", 3600)

    def get_current_config(self) -> Dict[str, Any]:
        return {
            "client_id": self._client_id,
            "client_secret": self._client_secret,
            "redirect_uri": self._redirect_uri,
            "access_token": self._access_token,
            "refresh_token": self._refresh_token,
            "expires_at": self._expires_at,
        }

    def _ensure_access_token(self) -> str:
        if not self._access_token or not self._refresh_token:
            raise ValueError("Not authenticated with Spotify")

        if time.time() > self._expires_at - 60:
            data = urllib.parse.urlencode(
                {"grant_type": "refresh_token", "refresh_token": self._refresh_token}
            ).encode("ascii")
            tokens = self._request_token(data)
            self.set_tokens(tokens)

        return self._access_token

    def _request_token(self, data: bytes) -> Dict[str, Any]:
        auth_string = f"{self._client_id}:{self._client_secret}"
        auth_b64 = base64.b64encode(auth_string.encode("ascii")).decode("ascii")
        req = urllib.request.Request(
            "https://accounts.spotify.com/api/token",
            data=data,
            headers={
                "Authorization": f"Basic {auth_b64}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        try:
            with urllib.request.urlopen(req) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8")
            raise RuntimeError(f"Spotify token error: {e.code} {err_body}")

    def _api_get(self, endpoint: str, params: Optional[Dict[str, Any]] = None) -> Any:
        token = self._ensure_access_token()
        url = f"https://api.spotify.com/v1/{endpoint}"
        if params:
            url += f"?{urllib.parse.urlencode(params)}"

        req = urllib.request.Request(
            url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}
        )
        try:
            with urllib.request.urlopen(req) as response:
                if response.status == 204:
                    return None
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8")
            raise RuntimeError(f"Spotify API error: {e.code} {err_body}")

    def _parse_artist(self, data: Dict[str, Any]) -> MusicArtist:
        return MusicArtist(
            provider_name=self.name,
            artist_id=data["id"],
            name=data["name"],
            uri=data.get("uri"),
            genres=tuple(data.get("genres", [])),
            metadata={"popularity": data.get("popularity")},
        )

    def _parse_track(self, data: Dict[str, Any]) -> MusicTrack:
        artists = tuple(self._parse_artist(a) for a in data.get("artists", []))
        album = data.get("album", {})
        return MusicTrack(
            provider_name=self.name,
            track_id=data["id"],
            name=data["name"],
            uri=data.get("uri"),
            duration_ms=data.get("duration_ms"),
            album_name=album.get("name"),
            artists=artists,
            metadata={
                "popularity": data.get("popularity"),
                "explicit": data.get("explicit", False),
            },
        )

    def fetch_top_artists(
        self, time_range: str = "short_term", limit: int = 50
    ) -> List[MusicArtist]:
        res = self._api_get("me/top/artists", {"time_range": time_range, "limit": limit})
        return [self._parse_artist(item) for item in res.get("items", [])]

    def fetch_top_tracks(self, time_range: str = "short_term", limit: int = 50) -> List[MusicTrack]:
        res = self._api_get("me/top/tracks", {"time_range": time_range, "limit": limit})
        return [self._parse_track(item) for item in res.get("items", [])]

    def fetch_recent_listening(
        self, after_timestamp_ms: Optional[int] = None
    ) -> List[MusicListeningEvent]:
        params = {"limit": 50}
        if after_timestamp_ms:
            params["after"] = after_timestamp_ms

        res = self._api_get("me/player/recently-played", params)
        events = []
        for item in res.get("items", []):
            track_data = item.get("track")
            if not track_data:
                continue

            track = self._parse_track(track_data)
            context = item.get("context") or {}

            events.append(
                MusicListeningEvent(
                    event_id=f"spot_{item.get('played_at')}_{track.track_id}",
                    provider_name=self.name,
                    track=track,
                    played_at=item.get("played_at"),
                    context_type=context.get("type"),
                    context_uri=context.get("uri"),
                    duration_played_ms=track.duration_ms,
                )
            )
        return events

    def fetch_currently_playing(self) -> Optional[MusicListeningEvent]:
        res = self._api_get("me/player/currently-playing")
        if not res or not res.get("item"):
            return None

        track_data = res.get("item")
        if not track_data or track_data.get("type") != "track":
            return None

        track = self._parse_track(track_data)
        context = res.get("context") or {}

        return MusicListeningEvent(
            event_id=f"spot_current_{int(time.time())}_{track.track_id}",
            provider_name=self.name,
            track=track,
            played_at=datetime.now(timezone.utc).isoformat(),
            context_type=context.get("type"),
            context_uri=context.get("uri"),
            duration_played_ms=res.get("progress_ms"),
        )

    def _parse_show(self, data: Dict[str, Any]) -> PodcastShow:
        return PodcastShow(
            provider_name=self.name,
            show_id=data["id"],
            name=data["name"],
            publisher=data.get("publisher"),
            uri=data.get("uri"),
            description=(data.get("description") or "")[:500],
            total_episodes=data.get("total_episodes"),
            metadata={
                "explicit": data.get("explicit", False),
                "languages": data.get("languages", []),
                "media_type": data.get("media_type"),
            },
        )

    def _parse_episode(self, data: Dict[str, Any], show_id: str = "") -> PodcastEpisode:
        return PodcastEpisode(
            provider_name=self.name,
            episode_id=data["id"],
            show_id=show_id or data.get("show", {}).get("id", ""),
            name=data["name"],
            uri=data.get("uri"),
            duration_ms=data.get("duration_ms"),
            release_date=data.get("release_date"),
            description=(data.get("description") or "")[:500],
            metadata={
                "explicit": data.get("explicit", False),
                "language": data.get("language"),
            },
        )

    def fetch_saved_shows(self, limit: int = 50) -> List[PodcastShow]:
        res = self._api_get("me/shows", {"limit": min(limit, 50)})
        if not res:
            return []
        shows = []
        for item in res.get("items", []):
            show_data = item.get("show")
            if show_data:
                shows.append(self._parse_show(show_data))
        return shows

    def fetch_saved_episodes(self, limit: int = 50) -> List[PodcastEpisode]:
        res = self._api_get("me/episodes", {"limit": min(limit, 50)})
        if not res:
            return []
        episodes = []
        for item in res.get("items", []):
            ep_data = item.get("episode")
            if ep_data:
                episodes.append(self._parse_episode(ep_data))
        return episodes

    def derive_profile(self) -> MusicProfileSnapshot:
        top_artists = self.fetch_top_artists("short_term", 20)
        top_tracks = self.fetch_top_tracks("short_term", 20)

        genres_count = {}
        for artist in top_artists:
            for g in artist.genres:
                genres_count[g] = genres_count.get(g, 0) + 1

        sorted_genres = sorted(genres_count.keys(), key=lambda k: genres_count[k], reverse=True)

        # Recent tracks (fallback if we need it)
        recent_events = self.fetch_recent_listening()
        recent_tracks = []
        seen = set()
        for ev in recent_events:
            if ev.track.track_id not in seen:
                seen.add(ev.track.track_id)
                recent_tracks.append(ev.track)

        # Vibe detection using shared heuristic
        from brain.integrations.music.recommend import detect_vibe

        vibe = detect_vibe(sorted_genres)

        # Podcasts (graceful if scope not granted)
        try:
            saved_shows = self.fetch_saved_shows(limit=50)
            recent_episodes = self.fetch_saved_episodes(limit=20)
        except Exception:
            saved_shows = []
            recent_episodes = []

        return MusicProfileSnapshot(
            provider_name=self.name,
            top_artists=tuple(top_artists),
            top_tracks=tuple(top_tracks),
            recent_tracks=tuple(recent_tracks[:20]),
            top_genres=tuple(sorted_genres[:10]),
            recent_vibe=vibe,
            saved_shows=tuple(saved_shows),
            recent_episodes=tuple(recent_episodes),
        )
