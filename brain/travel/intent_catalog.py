"""Travel intent catalog configuration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TravelIntentDefinition:
    intent_id: str
    title: str
    category: str
    risk_tier: str
    description: str
    trigger_keywords: tuple[str, ...]
    required_slots: tuple[str, ...]
    recommended_tools: tuple[str, ...]
    response_shape: str
    follow_up_questions: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "intent_id": self.intent_id,
            "title": self.title,
            "category": self.category,
            "risk_tier": self.risk_tier,
            "description": self.description,
            "trigger_keywords": list(self.trigger_keywords),
            "required_slots": list(self.required_slots),
            "recommended_tools": list(self.recommended_tools),
            "response_shape": self.response_shape,
            "follow_up_questions": list(self.follow_up_questions),
        }


TRAVEL_INTENT_CATALOG: tuple[TravelIntentDefinition, ...] = (
    TravelIntentDefinition(
        intent_id="midway_stay",
        title="Midway Stopover",
        category="planning",
        risk_tier="read_only",
        description="Find the best stopover stay roughly midway on a road-trip corridor.",
        trigger_keywords=("midway", "halfway", "between", "road trip", "stopover"),
        required_slots=("origin", "destination"),
        recommended_tools=("travel_midway_stays",),
        response_shape="ranked_midpoint_hotels",
        follow_up_questions=(
            "Should I optimize for minimal detour or premium hotel quality?",
            "Do you prefer city convenience or resort-style stopovers?",
        ),
    ),
    TravelIntentDefinition(
        intent_id="hotel_search",
        title="Hotel Search",
        category="planning",
        risk_tier="read_only",
        description="Recommend hotels for a destination and date range.",
        trigger_keywords=("hotel", "stay", "accommodation", "resort", "property"),
        required_slots=("destination",),
        recommended_tools=("travel_answer_query",),
        response_shape="ranked_hotels",
        follow_up_questions=(
            "Should I prioritize budget, luxury, or refundable options?",
            "Do you need specific amenities (pool, kids club, work desk)?",
        ),
    ),
    TravelIntentDefinition(
        intent_id="flight_search",
        title="Flight Search",
        category="planning",
        risk_tier="read_only",
        description="Recommend flight options between origin and destination.",
        trigger_keywords=("flight", "airfare", "ticket", "airline", "fare"),
        required_slots=("origin", "destination"),
        recommended_tools=("travel_answer_query",),
        response_shape="ranked_flights",
        follow_up_questions=(
            "Is schedule convenience more important than lowest fare?",
            "Do you need only refundable or only direct flights?",
        ),
    ),
    TravelIntentDefinition(
        intent_id="trip_plan",
        title="Trip Package Plan",
        category="planning",
        risk_tier="low_risk_mutation",
        description="Build and rank complete trip combinations (flight + hotel).",
        trigger_keywords=("plan trip", "trip plan", "complete trip", "package"),
        required_slots=("origin", "destination"),
        recommended_tools=(
            "travel_create_goal",
            "travel_generate_plans",
            "travel_simulate",
            "travel_recommend",
        ),
        response_shape="ranked_trip_options",
        follow_up_questions=(
            "Should I optimize for lower risk or lower price?",
            "Do you want me to keep only refundable combinations?",
        ),
    ),
    TravelIntentDefinition(
        intent_id="itinerary_builder",
        title="Daily Itinerary",
        category="planning",
        risk_tier="read_only",
        description="Generate a practical day-by-day itinerary template for a destination.",
        trigger_keywords=("itinerary", "day plan", "what to do", "things to do"),
        required_slots=("destination",),
        recommended_tools=("travel_answer_query",),
        response_shape="daily_itinerary",
        follow_up_questions=(
            "Should this be relaxed, balanced, or activity-packed?",
            "Any mobility, kids, or dietary constraints?",
        ),
    ),
    TravelIntentDefinition(
        intent_id="destination_discovery",
        title="Destination Discovery",
        category="discovery",
        risk_tier="read_only",
        description="Suggest destinations based on style, budget, and season intent.",
        trigger_keywords=(
            "where should i go",
            "recommend destination",
            "best place",
            "vacation ideas",
        ),
        required_slots=(),
        recommended_tools=("travel_answer_query",),
        response_shape="ranked_destinations",
        follow_up_questions=(
            "Do you want beach, mountains, city, or culture first?",
            "Are you optimizing for quick weekend or longer holiday?",
        ),
    ),
    TravelIntentDefinition(
        intent_id="budget_split",
        title="Budget Planning",
        category="optimization",
        risk_tier="read_only",
        description="Provide a smart budget split across transport, stay, activities, and buffer.",
        trigger_keywords=(
            "budget split",
            "budget breakdown",
            "how much should i spend",
            "cost plan",
        ),
        required_slots=(),
        recommended_tools=("travel_answer_query",),
        response_shape="budget_breakdown",
        follow_up_questions=(
            "What total budget should I optimize for?",
            "Is this a premium-comfort or strict-budget trip?",
        ),
    ),
    TravelIntentDefinition(
        intent_id="policy_guidance",
        title="Policy Guidance",
        category="governance",
        risk_tier="read_only",
        description="Summarize policy-sensitive guidance (refund, baggage, visa, cancellation).",
        trigger_keywords=("visa", "refund", "baggage", "cancellation", "policy", "rules"),
        required_slots=(),
        recommended_tools=("travel_answer_query", "travel_kg_query"),
        response_shape="policy_guidance",
        follow_up_questions=(
            "Do you want airline-specific rules for a shortlisted option?",
            "Should I prioritize fully refundable options only?",
        ),
    ),
    TravelIntentDefinition(
        intent_id="disruption_support",
        title="Disruption Recovery",
        category="servicing",
        risk_tier="low_risk_mutation",
        description="Provide a recovery playbook for delays, cancellations, and missed connections.",  # noqa: E501
        trigger_keywords=("delayed", "cancelled", "missed connection", "disruption", "rebook"),
        required_slots=(),
        recommended_tools=("travel_monitor", "travel_answer_query"),
        response_shape="recovery_checklist",
        follow_up_questions=(
            "Do you want the fastest arrival or lowest rebooking cost?",
            "Is refund preferred over immediate re-accommodation?",
        ),
    ),
    TravelIntentDefinition(
        intent_id="booking_assistance",
        title="Booking Assistance",
        category="execution",
        risk_tier="high_risk_mutation",
        description="Guide user through safe execution workflow before booking.",
        trigger_keywords=("book", "confirm booking", "reserve", "ticket now"),
        required_slots=("goal_id", "plan_id"),
        recommended_tools=("travel_book",),
        response_shape="action_plan",
        follow_up_questions=(
            "Do you want me to book the recommended plan now?",
            "Should I revalidate price/risk once before confirmation?",
        ),
    ),
    TravelIntentDefinition(
        intent_id="clarification_needed",
        title="Clarification",
        category="control",
        risk_tier="read_only",
        description="Collect missing route/date/budget slots before planning.",
        trigger_keywords=(),
        required_slots=("origin", "destination", "dates", "budget"),
        recommended_tools=("travel_answer_query",),
        response_shape="clarification_questions",
        follow_up_questions=(
            "What is your origin and destination?",
            "What dates and budget should I optimize for?",
        ),
    ),
    TravelIntentDefinition(
        intent_id="missing_query",
        title="Missing Query",
        category="control",
        risk_tier="read_only",
        description="Prompt user to provide a travel request.",
        trigger_keywords=(),
        required_slots=("query",),
        recommended_tools=("travel_answer_query",),
        response_shape="prompt_for_input",
        follow_up_questions=("What trip are you planning?",),
    ),
)


def list_travel_intents() -> list[dict[str, Any]]:
    return [item.to_dict() for item in TRAVEL_INTENT_CATALOG]


def get_travel_intent(intent_id: str) -> TravelIntentDefinition:
    token = str(intent_id or "").strip().lower()
    for item in TRAVEL_INTENT_CATALOG:
        if item.intent_id == token:
            return item
    for item in TRAVEL_INTENT_CATALOG:
        if item.intent_id == "clarification_needed":
            return item
    return TRAVEL_INTENT_CATALOG[0]
