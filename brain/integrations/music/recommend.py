"""Music recommendation logic, deterministic heuristic based."""

from dataclasses import dataclass
from typing import Dict, FrozenSet, List, Optional, Set

from brain.integrations.music.models import MusicTrack
from brain.integrations.music.store import MusicStore

# Mood → genre affinity mapping.  A track whose artist genres overlap
# with the target set scores higher.  Keys are user-facing mood labels.
MOOD_GENRE_MAP: Dict[str, FrozenSet[str]] = {
    "focus": frozenset(
        {
            "ambient",
            "classical",
            "lo-fi beats",
            "study",
            "piano",
            "instrumental",
            "chillhop",
            "post-rock",
            "minimal",
            "new age",
        }
    ),
    "chill": frozenset(
        {
            "chillout",
            "sleep",
            "lo-fi beats",
            "ambient",
            "downtempo",
            "soft rock",
            "bossa nova",
            "jazz",
            "trip-hop",
            "dream pop",
        }
    ),
    "energy": frozenset(
        {
            "edm",
            "workout",
            "dance",
            "house",
            "drum and bass",
            "electronic",
            "hardstyle",
            "techno",
            "pop",
            "hip hop",
        }
    ),
    "happy": frozenset(
        {
            "pop",
            "indie pop",
            "dance pop",
            "funk",
            "disco",
            "afrobeats",
            "reggaeton",
            "soul",
            "ska",
            "sunshine pop",
        }
    ),
    "sad": frozenset(
        {
            "sad",
            "emo",
            "slowcore",
            "singer-songwriter",
            "blues",
            "acoustic",
            "folk",
            "melancholia",
            "chamber pop",
            "dark ambient",
        }
    ),
    "workout": frozenset(
        {
            "workout",
            "edm",
            "hip hop",
            "trap",
            "drum and bass",
            "hardstyle",
            "electronic",
            "dubstep",
            "grime",
            "power metal",
        }
    ),
    "party": frozenset(
        {
            "dance",
            "edm",
            "pop",
            "hip hop",
            "reggaeton",
            "house",
            "disco",
            "latin",
            "afrobeats",
            "dancehall",
        }
    ),
    "sleep": frozenset(
        {
            "sleep",
            "ambient",
            "new age",
            "meditation",
            "drone",
            "nature sounds",
            "piano",
            "classical",
            "lo-fi beats",
            "chillout",
        }
    ),
}

# Genre → vibe mapping (checked in priority order).
_VIBE_GENRES: List[tuple] = [
    ("chill", {"sleep", "chillout", "ambient", "lo-fi beats", "downtempo", "new age"}),
    ("high-energy", {"workout", "edm", "hardstyle", "drum and bass", "dubstep", "techno"}),
    ("melancholic", {"sad", "emo", "slowcore", "blues", "dark ambient", "melancholia"}),
    ("upbeat", {"pop", "dance pop", "indie pop", "funk", "disco", "afrobeats"}),
    ("focused", {"classical", "instrumental", "piano", "study", "minimal", "post-rock"}),
]


def detect_vibe(top_genres: List[str]) -> str:
    """Derive a vibe label from the user's top genres."""
    genre_set = set(g.lower() for g in top_genres)
    best_vibe = "mixed"
    best_overlap = 0
    for vibe_name, vibe_genres in _VIBE_GENRES:
        overlap = len(genre_set & vibe_genres)
        if overlap > best_overlap:
            best_overlap = overlap
            best_vibe = vibe_name
    return best_vibe


def _score_track_for_mood(track: MusicTrack, target_genres: FrozenSet[str]) -> int:
    """Score a track by how many of its artist genres overlap the mood target."""
    score = 0
    for artist in track.artists:
        score += len(set(artist.genres) & target_genres)
    return score


def _build_rationale(best_track: MusicTrack, profile: dict, mood: str) -> str:
    top_genres = profile.get("top_genres", [])[:3]
    if top_genres:
        base = f"Based on your top genres ({', '.join(top_genres)}), this is a strong match."
    else:
        track_genres: list[str] = []
        for artist in best_track.artists:
            for genre in artist.genres:
                if genre not in track_genres:
                    track_genres.append(genre)
        if track_genres:
            base = f"This track matches the artist profile in your library ({', '.join(track_genres[:3])})."  # noqa: E501
        else:
            recent_vibe = profile.get("recent_vibe")
            if recent_vibe and recent_vibe != "mixed":
                base = f"This fits the {recent_vibe} vibe derived from your recent listening."
            else:
                base = "This is the strongest match from your synced listening history."

    if mood and mood in MOOD_GENRE_MAP:
        return f"Filtered for '{mood}' mood across your synced candidates. {base}"
    if mood:
        return f"'{mood}' isn't a recognized mood filter, but based on your profile: {base}"
    return base


@dataclass
class RecommendationResult:
    track: Optional[MusicTrack]
    candidates: List[MusicTrack]
    rationale: str
    vibe: str


class MusicRecommender:
    def __init__(self, store: MusicStore):
        self.store = store

    def recommend(self, provider_name: str, mood: Optional[str] = None) -> RecommendationResult:
        """Heuristic-based deterministic recommendation based on derived profile."""
        profile = self.store.get_latest_profile_snapshot(provider_name)

        if not profile:
            return RecommendationResult(
                track=None,
                candidates=[],
                rationale="No listening history or derived profile available yet. Run `sb music sync` first.",  # noqa: E501
                vibe="unknown",
            )

        # Build recently-played exclusion set
        recent_events = self.store.get_recent_listening(provider_name, limit=100)
        recent_ids: Set[str] = {ev.track.track_id for ev in recent_events[:20]}

        # Gather candidate tracks (top tracks not recently played)
        candidates: List[MusicTrack] = []
        for track_dict in profile.get("top_tracks", []):
            track_id = track_dict["id"]
            if track_id not in recent_ids:
                track = self.store.get_track(provider_name, track_id)
                if track:
                    candidates.append(track)

        # Fallback: recent tracks that aren't immediate repeats
        if not candidates:
            for track_dict in profile.get("recent_tracks", []):
                track_id = track_dict["id"]
                track = self.store.get_track(provider_name, track_id)
                if track:
                    candidates.append(track)

        if not candidates:
            return RecommendationResult(
                track=None,
                candidates=[],
                rationale="Not enough tracks in your history to make a recommendation.",
                vibe="unknown",
            )

        # Mood-based filtering and scoring
        mood_key = (mood or "").lower().strip()
        target_genres = MOOD_GENRE_MAP.get(mood_key)

        if target_genres:
            # Score candidates and sort by genre affinity
            scored = [(c, _score_track_for_mood(c, target_genres)) for c in candidates]
            scored.sort(key=lambda x: x[1], reverse=True)
            candidates = [c for c, _ in scored]

        best_track = candidates[0]
        vibe = (
            mood_key if mood_key in MOOD_GENRE_MAP else detect_vibe(profile.get("top_genres", []))
        )
        rationale = _build_rationale(best_track, profile, mood_key)

        return RecommendationResult(
            track=best_track,
            candidates=candidates[:5],
            rationale=rationale,
            vibe=vibe,
        )
