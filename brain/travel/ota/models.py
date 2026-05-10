"""Canonical OTA-grade travel models for intents, trip specs, offers, and tracing."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class TravelLob(str, Enum):
    FLIGHTS = "flights"
    HOTELS = "hotels"
    PACKAGES = "packages"
    TRAINS = "trains"
    BUSES = "buses"
    CABS = "cabs"
    ACTIVITIES = "activities"
    VISA = "visa"
    CRUISE = "cruise"
    FOREX = "forex"
    INSURANCE = "insurance"
    CORPORATE = "corporate"


class JourneyStage(str, Enum):
    INSPIRATION = "inspiration_planning"
    SHOPPING = "shopping_compare"
    BOOKING = "booking_payment"
    POST_BOOKING = "post_booking_management"
    SUPPORT = "support_disruption_refunds"


class IntentAction(str, Enum):
    DISCOVER = "discover"
    SEARCH = "search"
    COMPARE = "compare"
    BOOK = "book"
    CHANGE = "change"
    CANCEL = "cancel"
    STATUS = "status"
    SUPPORT = "support"


class TimeWindow(BaseModel):
    earliest: str = ""
    latest: str = ""


class TripLeg(BaseModel):
    origin: str = ""
    destination: str = ""
    date: str = ""
    time_window: TimeWindow = Field(default_factory=TimeWindow)


class Traveler(BaseModel):
    traveler_type: Literal["adult", "child", "infant"] = "adult"
    citizenship: str = ""
    dob: str = ""
    special_needs: list[str] = Field(default_factory=list)


class FlexibleDateSpec(BaseModel):
    start_date: str = ""
    end_date: str = ""
    flexibility_days: int = 0


class BudgetSpec(BaseModel):
    currency: str = "INR"
    hard_cap: float = 0.0
    preferred: float = 0.0


class PreferenceSpec(BaseModel):
    veg_friendly: bool = False
    hotel_stars_min: int = 0
    preferred_airlines: list[str] = Field(default_factory=list)
    seat_preference: str = ""
    baggage_preference: str = ""
    refundable_preferred: bool = False


class ConstraintSpec(BaseModel):
    red_eye_allowed: bool = True
    max_stops: int = 3
    max_layover_minutes: int = 720
    wheelchair_required: bool = False
    pet_friendly_required: bool = False


class DocumentStatus(BaseModel):
    passport_expiry: str = ""
    passport_valid: bool = False
    visa_required: bool | None = None
    visa_status: str = "unknown"


class CorporateMode(BaseModel):
    enabled: bool = False
    policy_flags: list[str] = Field(default_factory=list)
    gst_invoice_required: bool = False


class TripSpec(BaseModel):
    travelers: list[Traveler] = Field(default_factory=lambda: [Traveler()])
    trip_type: Literal["oneway", "roundtrip", "multicity", "openjaw"] = "oneway"
    legs: list[TripLeg] = Field(default_factory=list)
    flexible_dates: FlexibleDateSpec = Field(default_factory=FlexibleDateSpec)
    budget: BudgetSpec = Field(default_factory=BudgetSpec)
    preferences: PreferenceSpec = Field(default_factory=PreferenceSpec)
    constraints: ConstraintSpec = Field(default_factory=ConstraintSpec)
    documents: DocumentStatus = Field(default_factory=DocumentStatus)
    payment_preferences: list[str] = Field(default_factory=list)
    corporate_mode: CorporateMode = Field(default_factory=CorporateMode)
    locale: str = "en-IN"
    timezone: str = "Asia/Kolkata"
    metadata: dict[str, Any] = Field(default_factory=dict)

    def missing_slots(self) -> list[str]:
        missing: list[str] = []
        if not self.legs:
            missing.append("travel_legs")
            return missing
        first_leg = self.legs[0]
        if not first_leg.origin:
            missing.append("origin")
        if not first_leg.destination:
            missing.append("destination")
        if not first_leg.date and not self.flexible_dates.start_date:
            missing.append("date")
        return missing


class NormalizedOffer(BaseModel):
    lob: TravelLob
    offer_id: str
    provider: str = ""
    title: str = ""
    total_price: float = 0.0
    currency: str = "INR"
    refundable: bool = False
    score: float = 0.0
    rationale: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ToolCitation(BaseModel):
    title: str = ""
    snippet: str = ""
    url: str = ""
    date: str = ""


class ToolExecution(BaseModel):
    tool_name: str
    status: Literal["ok", "error", "unavailable"] = "ok"
    action: str = "search"
    input_payload: dict[str, Any] = Field(default_factory=dict)
    output_payload: dict[str, Any] = Field(default_factory=dict)
    error: str = ""
    citations: list[ToolCitation] = Field(default_factory=list)
    handoff_required: bool = False


class RoutingIntent(BaseModel):
    lob: TravelLob
    stage: JourneyStage
    action: IntentAction
    confidence: float = 0.0
    reason: str = ""


class RoutingResult(BaseModel):
    intents: list[RoutingIntent] = Field(default_factory=list)
    stage: JourneyStage = JourneyStage.SHOPPING
    confidence: float = 0.0
    clarification_questions: list[str] = Field(default_factory=list)


class DecisionRecord(BaseModel):
    decision_type: str
    intent_key: str = ""
    confidence: float = 0.0
    assumptions: list[str] = Field(default_factory=list)
    tool_selection: dict[str, str] = Field(default_factory=dict)
    ranking_rationale: list[str] = Field(default_factory=list)
    side_effect_approval: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


class WorkflowResult(BaseModel):
    lob: TravelLob
    stage: JourneyStage
    action: IntentAction
    offers: list[NormalizedOffer] = Field(default_factory=list)
    summary: str = ""
    follow_up_questions: list[str] = Field(default_factory=list)
    tool_executions: list[ToolExecution] = Field(default_factory=list)
    requires_approval: bool = False
    approval_message: str = ""
    side_effect_response: dict[str, Any] = Field(default_factory=dict)
    handoff_required: bool = False
