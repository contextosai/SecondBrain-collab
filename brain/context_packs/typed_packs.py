"""Typed, versioned context pack models for the ContextOS injection pipeline.

Provides ContextPackBase (shared pack envelope) and PreferencePack (portable
user-intelligence pack with per-field confidence, recency, and purpose scoping).
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field


# ── Enumerations ─────────────────────────────────────────────────────────────


class Purpose(str, Enum):
    SUPPORT = "support"
    PLANNING = "planning"
    MARKETING = "marketing"


class Sensitivity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Calibration(str, Enum):
    UNCALIBRATED = "uncalibrated"
    PLATT = "platt"
    ISOTONIC = "isotonic"


class EmbeddingSpace(str, Enum):
    USER_PROFILE = "user_profile"
    RECENT_INTENT = "recent_intent"
    LONG_HORIZON = "long_horizon"


class ProducerType(str, Enum):
    USER_LLM = "user_llm"
    HYBRID_RULES_ML = "hybrid_rules_ml"
    HUMAN_CURATED = "human_curated"


class SignalSource(str, Enum):
    CLICKSTREAM = "clickstream"
    SEARCH_QUERIES = "search_queries"
    BOOKINGS = "bookings"
    CANCELLATIONS = "cancellations"
    SUPPORT_TRANSCRIPTS = "support_transcripts"
    CAMPAIGN_INTERACTIONS = "campaign_interactions"
    CRM_NOTES = "crm_notes"
    EXPLICIT_USER_INPUTS = "explicit_user_inputs"


class PiiFlag(str, Enum):
    CONTAINS_CONTACT_HINT = "contains_contact_hint"
    CONTAINS_LOCATION_GRANULAR = "contains_location_granular"
    CONTAINS_PAYMENT_HINT = "contains_payment_hint"
    CONTAINS_HEALTH_HINT = "contains_health_hint"
    CONTAINS_MINORS_HINT = "contains_minors_hint"


class RedactionRule(str, Enum):
    REMOVE_PII = "remove_pii"
    BUCKETIZE_GEO = "bucketize_geo"
    DROP_FREE_TEXT_EVIDENCE = "drop_free_text_evidence"
    MASK_IDS = "mask_ids"


# ── Shared Building Blocks ───────────────────────────────────────────────────


class Confidence(BaseModel):
    score: float = Field(ge=0.0, le=1.0)
    calibration: Calibration = Calibration.UNCALIBRATED


class Recency(BaseModel):
    last_observed_at: str
    half_life_days: int = Field(ge=1, le=365)


class PackPolicy(BaseModel):
    sensitivity: Sensitivity = Sensitivity.MEDIUM
    pii_flags: list[PiiFlag] = Field(default_factory=list)
    consent_ref: str = ""
    redaction_rules: list[RedactionRule] = Field(default_factory=list)


class ModelLineage(BaseModel):
    producer: ProducerType = ProducerType.USER_LLM
    model_id: str = ""
    model_version: str = ""
    decoder_version: str = ""
    training_cutoff: str | None = None


class EmbeddingRef(BaseModel):
    space: EmbeddingSpace
    ref: str
    dims: int = Field(ge=64, le=8192)
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class ProvenanceSignal(BaseModel):
    source: SignalSource
    weight: float = Field(ge=0.0, le=1.0)


class ProvenanceWindows(BaseModel):
    short_horizon_days: int = Field(ge=1, le=30, default=14)
    long_horizon_days: int = Field(ge=30, le=730, default=180)


class Provenance(BaseModel):
    signals: list[ProvenanceSignal] = Field(default_factory=list, min_length=0)
    windows: ProvenanceWindows = Field(default_factory=ProvenanceWindows)
    evidence_refs: list[str] = Field(default_factory=list)


# ── ContextPackBase ──────────────────────────────────────────────────────────


class ContextPackBase(BaseModel):
    """Base model for all typed context packs."""

    pack_type: str
    pack_version: str = "1.0.0"
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    purpose_scopes: list[Purpose] = Field(default_factory=list, min_length=0)
    policy: PackPolicy = Field(default_factory=PackPolicy)


# ── Preference Field Models ──────────────────────────────────────────────────


class PrefField(BaseModel):
    """Generic preference field with confidence, recency, and purpose tags."""

    value: Any = None
    confidence: Confidence = Field(default_factory=lambda: Confidence(score=0.5))
    recency: Recency = Field(
        default_factory=lambda: Recency(
            last_observed_at=datetime.now(timezone.utc).isoformat(),
            half_life_days=90,
        )
    )
    purpose_tags: list[Purpose] = Field(default_factory=list, min_length=0)
    evidence_refs: list[str] = Field(default_factory=list)


class BudgetField(BaseModel):
    band: str = "mid"  # ultra_budget | budget | mid | premium | luxury
    range_hint: dict[str, Any] | None = None
    confidence: Confidence = Field(default_factory=lambda: Confidence(score=0.5))
    recency: Recency = Field(
        default_factory=lambda: Recency(
            last_observed_at=datetime.now(timezone.utc).isoformat(),
            half_life_days=60,
        )
    )
    purpose_tags: list[Purpose] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)


class DietaryField(BaseModel):
    diet_type: str = (
        "unknown"  # vegetarian | vegan | eggetarian | jain | halal_pref | no_restriction | unknown
    )
    allergy_flags: list[str] = Field(default_factory=list)
    confidence: Confidence = Field(default_factory=lambda: Confidence(score=0.5))
    recency: Recency = Field(
        default_factory=lambda: Recency(
            last_observed_at=datetime.now(timezone.utc).isoformat(),
            half_life_days=180,
        )
    )
    purpose_tags: list[Purpose] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)


class AccommodationField(BaseModel):
    hotel_style: str = "any"  # business | boutique | resort | homestay | apartment | any
    star_pref: str = "any"  # 2 | 3 | 4 | 5 | any
    room_pref: str = "any"  # standard | deluxe | suite | any
    amenities: list[str] = Field(default_factory=list)
    confidence: Confidence = Field(default_factory=lambda: Confidence(score=0.5))
    recency: Recency = Field(
        default_factory=lambda: Recency(
            last_observed_at=datetime.now(timezone.utc).isoformat(),
            half_life_days=90,
        )
    )
    purpose_tags: list[Purpose] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)


class FlightPref(BaseModel):
    time_of_day: str = "any"  # early_morning | day | evening | red_eye_avoid | any
    stops: str = "any"  # nonstop | one_stop_ok | any
    airline_affinity: list[str] = Field(default_factory=list)


class TrainPref(BaseModel):
    travel_class: str = "any"  # sleeper | 3a | 2a | 1a | cc | any


class CabPref(BaseModel):
    vehicle_type: str = "any"  # sedan | suv | any


class TransportField(BaseModel):
    flight_pref: FlightPref = Field(default_factory=FlightPref)
    train_pref: TrainPref = Field(default_factory=TrainPref)
    cab_pref: CabPref = Field(default_factory=CabPref)
    confidence: Confidence = Field(default_factory=lambda: Confidence(score=0.5))
    recency: Recency = Field(
        default_factory=lambda: Recency(
            last_observed_at=datetime.now(timezone.utc).isoformat(),
            half_life_days=120,
        )
    )
    purpose_tags: list[Purpose] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)


class ActivitiesField(BaseModel):
    pace: str = "unknown"  # relaxed | balanced | packed | unknown
    interests: list[str] = Field(default_factory=list)
    confidence: Confidence = Field(default_factory=lambda: Confidence(score=0.5))
    recency: Recency = Field(
        default_factory=lambda: Recency(
            last_observed_at=datetime.now(timezone.utc).isoformat(),
            half_life_days=120,
        )
    )
    purpose_tags: list[Purpose] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)


class TimingField(BaseModel):
    lead_time_days: int = Field(ge=0, le=365, default=14)
    seasonality: str = "any"  # weekends | school_holidays | festive | offseason | any
    confidence: Confidence = Field(default_factory=lambda: Confidence(score=0.5))
    recency: Recency = Field(
        default_factory=lambda: Recency(
            last_observed_at=datetime.now(timezone.utc).isoformat(),
            half_life_days=30,
        )
    )
    purpose_tags: list[Purpose] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)


class CompanionsField(BaseModel):
    mode: str = "unknown"  # solo | couple | family | friends | business | unknown
    confidence: Confidence = Field(default_factory=lambda: Confidence(score=0.5))
    recency: Recency = Field(
        default_factory=lambda: Recency(
            last_observed_at=datetime.now(timezone.utc).isoformat(),
            half_life_days=90,
        )
    )
    purpose_tags: list[Purpose] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)


# ── Preferences Container ───────────────────────────────────────────────────


class Preferences(BaseModel):
    """Structured preference fields, each with confidence/recency/purpose."""

    travel_style: PrefField = Field(default_factory=PrefField)
    budget: BudgetField = Field(default_factory=BudgetField)
    dietary: DietaryField = Field(default_factory=DietaryField)
    accommodation: AccommodationField = Field(default_factory=AccommodationField)
    transport: TransportField = Field(default_factory=TransportField)
    activities: ActivitiesField = Field(default_factory=ActivitiesField)
    timing: TimingField = Field(default_factory=TimingField)
    companions: CompanionsField = Field(default_factory=CompanionsField)
    brand_affinity: PrefField | None = None
    risk_tolerance: PrefField | None = None
    support_friction_sensitivity: PrefField | None = None


# ── PreferencePack ───────────────────────────────────────────────────────────


class PreferencePack(ContextPackBase):
    """Portable, versioned user-intelligence pack.

    Compiled once, injected many times. Each preference field carries its own
    confidence, recency, and purpose tags for field-level access control.
    """

    pack_type: str = "PreferencePack"
    user_sid: str = ""
    model_lineage: ModelLineage = Field(default_factory=ModelLineage)
    embedding_refs: list[EmbeddingRef] = Field(default_factory=list)
    preferences: Preferences = Field(default_factory=Preferences)
    provenance: Provenance = Field(default_factory=Provenance)

    @staticmethod
    def example_pack_id() -> str:
        return f"pref_{uuid4().hex[:12]}"
