"""Schemas for Travel Concierge with Memory + Replanning.

Core types
----------
ConciergePreferences  – learned constraints (dietary, pace, style, budget tier)
ItineraryDay          – one day of the trip (activities, meals, transport)
EmergencyInfo         – destination-specific emergency contacts
TripPack              – hero artifact: shareable one-page trip pack
DisruptionEvent       – something went wrong (hotel unavailable, flight delayed …)
PolicyViolation       – a commonsense rule that the plan breaks
ReplanResult          – what changed, what was preserved, updated TripPack
ConciergeSession      – persistent state for one user's planning conversation
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _uid() -> str:
    return uuid.uuid4().hex[:12]


# ── Preferences ──────────────────────────────────────────────────────────────


@dataclass
class ConciergePreferences:
    """Learned user constraints and soft preferences."""

    dietary: str = "any"
    """vegetarian | vegan | jain | halal | non_veg | any"""

    hotel_style: str = "comfort"
    """budget | comfort | luxury | boutique | heritage"""

    travel_pace: str = "moderate"
    """slow (≤3 activities/day) | moderate (≤5) | fast (6+)"""

    budget_tier: str = "mid_range"
    """budget | mid_range | premium | luxury"""

    preferred_transport: str = "flight"
    """flight | train | road | any"""

    avoid: list[str] = field(default_factory=list)
    """Things to avoid: 'crowded_malls', 'spicy_food', 'early_mornings' …"""

    low_hassle: bool = False
    """Prefer direct flights, no tight connections, simple logistics."""

    arrive_by: str = ""
    """Hard arrival time constraint, e.g. '22:00'."""

    min_hotel_stars: int = 3

    def to_dict(self) -> dict[str, Any]:
        return {
            "dietary": self.dietary,
            "hotel_style": self.hotel_style,
            "travel_pace": self.travel_pace,
            "budget_tier": self.budget_tier,
            "preferred_transport": self.preferred_transport,
            "avoid": list(self.avoid),
            "low_hassle": self.low_hassle,
            "arrive_by": self.arrive_by,
            "min_hotel_stars": self.min_hotel_stars,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ConciergePreferences:
        return cls(
            dietary=d.get("dietary", "any"),
            hotel_style=d.get("hotel_style", "comfort"),
            travel_pace=d.get("travel_pace", "moderate"),
            budget_tier=d.get("budget_tier", "mid_range"),
            preferred_transport=d.get("preferred_transport", "flight"),
            avoid=list(d.get("avoid", [])),
            low_hassle=bool(d.get("low_hassle", False)),
            arrive_by=d.get("arrive_by", ""),
            min_hotel_stars=int(d.get("min_hotel_stars", 3)),
        )

    def merge(self, other: ConciergePreferences) -> ConciergePreferences:
        """Return a new preferences object with *other* values taking priority
        over self wherever they differ from the default."""
        defaults = ConciergePreferences()
        return ConciergePreferences(
            dietary=other.dietary if other.dietary != defaults.dietary else self.dietary,
            hotel_style=other.hotel_style
            if other.hotel_style != defaults.hotel_style
            else self.hotel_style,
            travel_pace=other.travel_pace
            if other.travel_pace != defaults.travel_pace
            else self.travel_pace,
            budget_tier=other.budget_tier
            if other.budget_tier != defaults.budget_tier
            else self.budget_tier,
            preferred_transport=other.preferred_transport
            if other.preferred_transport != defaults.preferred_transport
            else self.preferred_transport,
            avoid=list(dict.fromkeys(self.avoid + other.avoid)),
            low_hassle=other.low_hassle or self.low_hassle,
            arrive_by=other.arrive_by or self.arrive_by,
            min_hotel_stars=max(self.min_hotel_stars, other.min_hotel_stars),
        )


# ── Itinerary ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ItineraryDay:
    day: int
    date: str
    activities: tuple[str, ...] = ()
    meals: tuple[str, ...] = ()
    """Meal suggestions (filtered for dietary preference)."""
    accommodation: str = ""
    transport: str = ""
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "day": self.day,
            "date": self.date,
            "activities": list(self.activities),
            "meals": list(self.meals),
            "accommodation": self.accommodation,
            "transport": self.transport,
            "notes": self.notes,
        }


# ── Emergency Info ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class EmergencyInfo:
    police: str = "100"
    ambulance: str = "108"
    fire: str = "101"
    tourist_helpline: str = "1800-111-363"
    hospital: str = ""
    nearest_embassy: str = ""
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "police": self.police,
            "ambulance": self.ambulance,
            "fire": self.fire,
            "tourist_helpline": self.tourist_helpline,
            "hospital": self.hospital,
            "nearest_embassy": self.nearest_embassy,
            "notes": self.notes,
        }


# ── Trip Pack ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class TripPack:
    """Shareable one-page trip pack — the hero output artifact."""

    trip_id: str
    title: str
    origin: str
    destination: str
    date_start: str
    date_end: str
    itinerary: tuple[ItineraryDay, ...] = ()
    flight_summary: str = ""
    hotel_summary: str = ""
    food_guide: tuple[str, ...] = ()
    check_in_notes: tuple[str, ...] = ()
    emergency_info: EmergencyInfo = field(default_factory=EmergencyInfo)
    total_cost: float = 0.0
    currency: str = "INR"
    generated_at: str = field(default_factory=_now)
    shareable_text: str = ""
    """Rendered markdown for sharing."""

    def to_dict(self) -> dict[str, Any]:
        return {
            "trip_id": self.trip_id,
            "title": self.title,
            "origin": self.origin,
            "destination": self.destination,
            "date_start": self.date_start,
            "date_end": self.date_end,
            "itinerary": [d.to_dict() for d in self.itinerary],
            "flight_summary": self.flight_summary,
            "hotel_summary": self.hotel_summary,
            "food_guide": list(self.food_guide),
            "check_in_notes": list(self.check_in_notes),
            "emergency_info": self.emergency_info.to_dict(),
            "total_cost": self.total_cost,
            "currency": self.currency,
            "generated_at": self.generated_at,
            "shareable_text": self.shareable_text,
        }


# ── Disruption ────────────────────────────────────────────────────────────────


@dataclass
class DisruptionEvent:
    """Something went wrong — trigger for replanning."""

    event_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    event_type: str = "unknown"
    """hotel_unavailable | flight_delayed | flight_cancelled | price_spike | weather | sold_out"""

    affected_component: str = ""
    """hotel | outbound_flight | return_flight | activity"""

    description: str = ""
    severity: str = "medium"
    """low | medium | high | critical"""

    detected_at: str = field(default_factory=_now)
    metadata: dict[str, Any] = field(default_factory=dict)
    """Extra context: delay_minutes, new_price, unavailable_dates …"""

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "event_type": self.event_type,
            "affected_component": self.affected_component,
            "description": self.description,
            "severity": self.severity,
            "detected_at": self.detected_at,
            "metadata": dict(self.metadata),
        }


# ── Policy Violation ──────────────────────────────────────────────────────────


@dataclass
class PolicyViolation:
    rule: str
    description: str
    severity: str = "warning"
    """info | warning | error"""
    suggestion: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule": self.rule,
            "description": self.description,
            "severity": self.severity,
            "suggestion": self.suggestion,
        }


# ── Replan Result ─────────────────────────────────────────────────────────────


@dataclass
class ReplanResult:
    """What the replanner changed, what it preserved, and the updated trip pack."""

    original_plan_id: str
    new_plan_id: str = field(default_factory=_uid)
    disruption: DisruptionEvent = field(default_factory=DisruptionEvent)
    changes: list[str] = field(default_factory=list)
    preserved: list[str] = field(default_factory=list)
    cost_delta: float = 0.0
    confidence: float = 0.0
    trip_pack: TripPack | None = None
    policy_violations: list[PolicyViolation] = field(default_factory=list)
    replanned_at: str = field(default_factory=_now)
    fallback_used: bool = False
    """True when no alternative was found and a mock/fallback was used."""

    def to_dict(self) -> dict[str, Any]:
        return {
            "original_plan_id": self.original_plan_id,
            "new_plan_id": self.new_plan_id,
            "disruption": self.disruption.to_dict(),
            "changes": list(self.changes),
            "preserved": list(self.preserved),
            "cost_delta": self.cost_delta,
            "confidence": self.confidence,
            "trip_pack": self.trip_pack.to_dict() if self.trip_pack else None,
            "policy_violations": [v.to_dict() for v in self.policy_violations],
            "replanned_at": self.replanned_at,
            "fallback_used": self.fallback_used,
        }


# ── Concierge Session ─────────────────────────────────────────────────────────


@dataclass
class ConciergeSession:
    """Persistent state for one user's travel planning conversation."""

    session_id: str
    user_id: str = "default"
    preferences: ConciergePreferences = field(default_factory=ConciergePreferences)
    active_plan: dict[str, Any] = field(default_factory=dict)
    """Latest cognitive-loop response dict (flights, hotels, recommendations …)."""

    trip_pack: TripPack | None = None
    disruption_history: list[DisruptionEvent] = field(default_factory=list)
    replan_history: list[ReplanResult] = field(default_factory=list)
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)

    # Derived shortcuts into active_plan for the replanner
    @property
    def origin(self) -> str:
        return self.active_plan.get("origin", "")

    @property
    def destination(self) -> str:
        return self.active_plan.get("destination", "")

    @property
    def date_start(self) -> str:
        return self.active_plan.get("date_start", "")

    @property
    def date_end(self) -> str:
        return self.active_plan.get("date_end", "")

    @property
    def budget(self) -> float:
        return float(self.active_plan.get("budget", 0))

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "user_id": self.user_id,
            "preferences": self.preferences.to_dict(),
            "active_plan": dict(self.active_plan),
            "trip_pack": self.trip_pack.to_dict() if self.trip_pack else None,
            "disruption_history": [d.to_dict() for d in self.disruption_history],
            "replan_history": [r.to_dict() for r in self.replan_history],
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
