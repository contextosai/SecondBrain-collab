"""Schema models for compiled travel user context."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class InterpretablePreferences:
    veg_friendly: bool = False
    hotel_star_pref: tuple[int, ...] = ()
    trip_duration_mode: str = "weekend"
    comfort_vs_price: float = 0.5

    def to_dict(self) -> dict[str, Any]:
        return {
            "veg_friendly": self.veg_friendly,
            "hotel_star_pref": list(self.hotel_star_pref),
            "trip_duration_mode": self.trip_duration_mode,
            "comfort_vs_price": round(float(self.comfort_vs_price), 4),
        }


@dataclass(frozen=True)
class UserContext:
    user_id: str
    segments: tuple[str, ...] = ()
    embeddings: dict[str, list[float]] = field(default_factory=dict)
    interpretable_prefs: InterpretablePreferences = field(default_factory=InterpretablePreferences)

    def to_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "segments": list(self.segments),
            "embeddings": dict(self.embeddings),
            "interpretable_prefs": self.interpretable_prefs.to_dict(),
        }


@dataclass(frozen=True)
class RealTimeContext:
    intent: str
    constraints: dict[str, Any] = field(default_factory=dict)
    origin_city: str = ""
    travel_party: dict[str, Any] = field(default_factory=lambda: {"adults": 1, "kids": 0})

    def to_dict(self) -> dict[str, Any]:
        return {
            "intent": self.intent,
            "constraints": dict(self.constraints),
            "origin_city": self.origin_city,
            "travel_party": dict(self.travel_party),
        }


@dataclass(frozen=True)
class SessionContext:
    session_id: str
    channel: str = "chat"
    locale: str = "en-IN"
    recent_views: tuple[str, ...] = ()
    recent_searches: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "channel": self.channel,
            "locale": self.locale,
            "recent_views": list(self.recent_views),
            "recent_searches": [dict(v) for v in self.recent_searches],
        }


@dataclass(frozen=True)
class ContextPolicy:
    consent: dict[str, bool] = field(
        default_factory=lambda: {"personalization": True, "marketing": False}
    )
    pii_mode: str = "reference_only"

    def to_dict(self) -> dict[str, Any]:
        return {
            "consent": dict(self.consent),
            "pii_mode": self.pii_mode,
        }


@dataclass(frozen=True)
class ContextQuality:
    freshness_sec: int = 0
    confidence: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "freshness_sec": int(self.freshness_sec),
            "confidence": round(float(self.confidence), 4),
        }


@dataclass(frozen=True)
class CompiledContextPack:
    user: UserContext
    real_time: RealTimeContext
    session: SessionContext
    policy: ContextPolicy
    quality: ContextQuality
    retrieval_context: dict[str, Any] = field(default_factory=dict)
    trip_spec: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "user": self.user.to_dict(),
            "real_time": self.real_time.to_dict(),
            "session": self.session.to_dict(),
            "policy": self.policy.to_dict(),
            "quality": self.quality.to_dict(),
            "retrieval_context": dict(self.retrieval_context),
            "trip_spec": dict(self.trip_spec),
        }
