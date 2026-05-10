"""Typed data models for the cognitive travel system."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class TravelGoal:
    goal_id: str
    destination: str
    status: str = "planning"
    goal_type: str = "trip"
    user_id: str = "default"
    origin: str = ""
    date_start: str = ""
    date_end: str = ""
    budget_amount: float = 0.0
    budget_currency: str = "INR"
    preferences: dict[str, Any] = field(default_factory=dict)
    risk_profile: dict[str, Any] = field(default_factory=dict)
    constraints: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal_id": self.goal_id,
            "destination": self.destination,
            "status": self.status,
            "goal_type": self.goal_type,
            "user_id": self.user_id,
            "origin": self.origin,
            "date_start": self.date_start,
            "date_end": self.date_end,
            "budget_amount": self.budget_amount,
            "budget_currency": self.budget_currency,
            "preferences": dict(self.preferences),
            "risk_profile": dict(self.risk_profile),
            "constraints": dict(self.constraints),
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class TravelEvent:
    event_id: str
    goal_id: str
    event_type: str
    user_id: str = "default"
    payload: dict[str, Any] = field(default_factory=dict)
    created_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "goal_id": self.goal_id,
            "event_type": self.event_type,
            "user_id": self.user_id,
            "payload": dict(self.payload),
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class TravelPreference:
    pref_id: str
    user_id: str
    category: str
    key: str
    value: str = ""
    confidence: float = 0.5
    source_type: str = "stated"
    source_goal_ids: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None
    last_used_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "pref_id": self.pref_id,
            "user_id": self.user_id,
            "category": self.category,
            "key": self.key,
            "value": self.value,
            "confidence": self.confidence,
            "source_type": self.source_type,
            "source_goal_ids": list(self.source_goal_ids),
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_used_at": self.last_used_at,
        }


@dataclass(frozen=True)
class TravelPlanComponent:
    component_type: str  # flight|hotel|activity
    provider: str = ""
    details: dict[str, Any] = field(default_factory=dict)
    cost: float = 0.0
    currency: str = "INR"

    def to_dict(self) -> dict[str, Any]:
        return {
            "component_type": self.component_type,
            "provider": self.provider,
            "details": dict(self.details),
            "cost": self.cost,
            "currency": self.currency,
        }


@dataclass(frozen=True)
class TravelPlan:
    plan_id: str
    goal_id: str
    plan_version: int = 1
    status: str = "candidate"
    total_cost: float = 0.0
    currency: str = "INR"
    components: list[TravelPlanComponent] = field(default_factory=list)
    scores: dict[str, Any] = field(default_factory=dict)
    risks: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "goal_id": self.goal_id,
            "plan_version": self.plan_version,
            "status": self.status,
            "total_cost": self.total_cost,
            "currency": self.currency,
            "components": [c.to_dict() for c in self.components],
            "scores": dict(self.scores),
            "risks": dict(self.risks),
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class FlightSearchResult:
    flight_id: str
    airline: str
    origin: str
    destination: str
    departure: str
    arrival: str
    duration_minutes: int
    stops: int = 0
    seat_class: str = "economy"
    price: float = 0.0
    currency: str = "INR"
    refundable: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "flight_id": self.flight_id,
            "airline": self.airline,
            "origin": self.origin,
            "destination": self.destination,
            "departure": self.departure,
            "arrival": self.arrival,
            "duration_minutes": self.duration_minutes,
            "stops": self.stops,
            "seat_class": self.seat_class,
            "price": self.price,
            "currency": self.currency,
            "refundable": self.refundable,
        }


@dataclass(frozen=True)
class HotelSearchResult:
    hotel_id: str
    name: str
    location: str
    stars: int
    check_in: str
    check_out: str
    price_per_night: float = 0.0
    total_price: float = 0.0
    currency: str = "INR"
    amenities: list[str] = field(default_factory=list)
    refundable: bool = True
    source: str = "mock"  # "mcp" for live data, "mock" for simulated

    def to_dict(self) -> dict[str, Any]:
        return {
            "hotel_id": self.hotel_id,
            "name": self.name,
            "location": self.location,
            "stars": self.stars,
            "check_in": self.check_in,
            "check_out": self.check_out,
            "price_per_night": self.price_per_night,
            "total_price": self.total_price,
            "currency": self.currency,
            "amenities": list(self.amenities),
            "refundable": self.refundable,
        }


@dataclass(frozen=True)
class SimulationResult:
    plan_id: str
    num_simulations: int
    delay_probability: float = 0.0
    cancellation_probability: float = 0.0
    avg_delay_minutes: float = 0.0
    refund_complexity_score: float = 0.0
    risk_penalty: float = 0.0
    adjusted_score: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "num_simulations": self.num_simulations,
            "delay_probability": self.delay_probability,
            "cancellation_probability": self.cancellation_probability,
            "avg_delay_minutes": self.avg_delay_minutes,
            "refund_complexity_score": self.refund_complexity_score,
            "risk_penalty": self.risk_penalty,
            "adjusted_score": self.adjusted_score,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class DisruptionAlert:
    alert_id: str
    goal_id: str
    alert_type: str  # flight_delayed|flight_cancelled|weather_alert
    severity: str = "medium"  # low|medium|high|critical
    description: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "alert_id": self.alert_id,
            "goal_id": self.goal_id,
            "alert_type": self.alert_type,
            "severity": self.severity,
            "description": self.description,
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
        }
