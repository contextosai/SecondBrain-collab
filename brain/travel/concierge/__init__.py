"""Travel Concierge — memory-aware planner with adaptive replanning.

Public surface
--------------
TravelConciergeService   – main service: plan, replan, get_trip_pack
ConciergeSessionStore    – SQLite-backed session persistence
TripPackBuilder          – LLM-personalised trip pack (template fallback)
TripPolicyChecker        – commonsense validation (timing, budget, dietary)
TripReplanner            – disruption handler (hotel unavailable, flight delayed …)
ConciergeMemoryAgent     – LLM preference extraction + recall (regex fallback)
parse_disruption         – LLM-classify / regex NL → DisruptionEvent

Schemas
-------
ConciergePreferences, TripPack, ItineraryDay, EmergencyInfo,
DisruptionEvent, PolicyViolation, ReplanResult, ConciergeSession
"""

from .memory_agent import ConciergeMemoryAgent
from .policy_checker import TripPolicyChecker
from .replanner import TripReplanner, parse_disruption
from .schemas import (
    ConciergePreferences,
    ConciergeSession,
    DisruptionEvent,
    EmergencyInfo,
    ItineraryDay,
    PolicyViolation,
    ReplanResult,
    TripPack,
)
from .service import TravelConciergeService
from .session_store import ConciergeSessionStore
from .trip_pack import TripPackBuilder

__all__ = [
    # Service layer
    "TravelConciergeService",
    "ConciergeSessionStore",
    "TripPackBuilder",
    "TripPolicyChecker",
    "TripReplanner",
    "ConciergeMemoryAgent",
    "parse_disruption",
    # Schemas
    "ConciergePreferences",
    "ConciergeSession",
    "DisruptionEvent",
    "EmergencyInfo",
    "ItineraryDay",
    "PolicyViolation",
    "ReplanResult",
    "TripPack",
]
