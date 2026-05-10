"""Music sync logic for providers."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional
import logging

from brain.integrations.music.models import MusicProvider
from brain.integrations.music.store import MusicStore

logger = logging.getLogger(__name__)

TIME_RANGES: List[str] = ["short_term", "medium_term", "long_term"]


class MusicSyncService:
    def __init__(
        self,
        store: MusicStore,
        *,
        person_id: Optional[str] = None,
        graph_db_path: Optional[Path] = None,
    ):
        self.store = store
        self._person_id = person_id
        self._graph_db_path = graph_db_path

    def sync_provider(self, provider: MusicProvider) -> Dict[str, Any]:
        """Sync a single music provider across all time ranges."""
        if not provider.is_connected():
            return {"status": "error", "message": f"{provider.name} is not connected"}

        stats: Dict[str, Any] = {
            "top_artists_fetched": 0,
            "top_tracks_fetched": 0,
            "recent_events_fetched": 0,
            "currently_playing": False,
            "profile_derived": False,
            "time_ranges_synced": [],
        }

        try:
            # 1. Top Artists — all time ranges
            for time_range in TIME_RANGES:
                top_artists = provider.fetch_top_artists(time_range=time_range, limit=50)
                for artist in top_artists:
                    self.store.upsert_artist(artist)
                self.store.save_top_item_snapshots(
                    provider.name, "artist", time_range, [a.artist_id for a in top_artists]
                )
                stats["top_artists_fetched"] += len(top_artists)

            # 2. Top Tracks — all time ranges
            for time_range in TIME_RANGES:
                top_tracks = provider.fetch_top_tracks(time_range=time_range, limit=50)
                for track in top_tracks:
                    self.store.upsert_track(track)
                self.store.save_top_item_snapshots(
                    provider.name, "track", time_range, [t.track_id for t in top_tracks]
                )
                stats["top_tracks_fetched"] += len(top_tracks)

            stats["time_ranges_synced"] = list(TIME_RANGES)

            # 3. Recent Listening
            recent_events = provider.fetch_recent_listening()
            if recent_events:
                for event in recent_events:
                    self.store.upsert_track(event.track)
                self.store.insert_listening_events(recent_events)
            stats["recent_events_fetched"] = len(recent_events)

            # 4. Currently Playing
            current_event = provider.fetch_currently_playing()
            if current_event:
                self.store.upsert_track(current_event.track)
                self.store.insert_listening_events([current_event])
                stats["currently_playing"] = True

            # 5. Podcasts — saved shows and recent episodes (graceful on scope error)
            try:
                saved_shows = provider.fetch_saved_shows(limit=50)
                for show in saved_shows:
                    self.store.upsert_show(show)
                stats["saved_shows_fetched"] = len(saved_shows)

                saved_episodes = provider.fetch_saved_episodes(limit=50)
                for ep in saved_episodes:
                    self.store.upsert_episode(ep)
                stats["saved_episodes_fetched"] = len(saved_episodes)
            except Exception as exc:
                logger.warning("Podcast sync skipped: %s", exc)
                stats["saved_shows_fetched"] = 0
                stats["saved_episodes_fetched"] = 0
                stats["podcast_error"] = str(exc)

            # 6. Derive Profile
            profile = provider.derive_profile()
            profile_dict = {
                "top_artists": [
                    {"id": a.artist_id, "name": a.name, "genres": list(a.genres)}
                    for a in profile.top_artists
                ],
                "top_tracks": [
                    {"id": t.track_id, "name": t.name, "album": t.album_name}
                    for t in profile.top_tracks
                ],
                "recent_tracks": [
                    {"id": t.track_id, "name": t.name} for t in profile.recent_tracks
                ],
                "top_genres": list(profile.top_genres),
                "recent_vibe": profile.recent_vibe,
                "saved_shows": [
                    {"id": s.show_id, "name": s.name, "publisher": s.publisher}
                    for s in profile.saved_shows
                ],
                "recent_episodes": [
                    {"id": e.episode_id, "name": e.name, "show_id": e.show_id}
                    for e in profile.recent_episodes
                ],
            }
            self.store.save_profile_snapshot(provider.name, profile_dict)
            stats["profile_derived"] = True

            # 7. Record sync run
            self.store.record_sync_run(provider.name, "success", stats)

            # 8. Bridge to people graph (if person_id provided)
            if self._person_id and self._graph_db_path:
                try:
                    from brain.graph.people import PeopleGraphService

                    pgs = PeopleGraphService(self._graph_db_path)
                    graph_result = pgs.sync_from_music_profile(
                        person_id=self._person_id,
                        provider_name=provider.name,
                        profile=profile_dict,
                    )
                    stats["people_graph_linked"] = graph_result.get("linked", False)
                except Exception:
                    logger.debug("People graph sync skipped (not available)", exc_info=True)

            return {"status": "success", "stats": stats}

        except Exception as e:
            logger.exception(f"Sync failed for {provider.name}")
            self.store.record_sync_run(provider.name, "error", stats, error=str(e))
            return {"status": "error", "message": str(e), "stats": stats}
