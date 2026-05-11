"""Holistic travel pocket assistant orchestration for natural-language queries."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from brain.config import get_settings
from brain.eval.prompt_runtime import generate_with_prompt
from brain.prompts import PromptStore
from brain.providers import make_provider
from brain.state.event_log import EventLog
from brain.travel.cognitive import CognitiveTravelCoordinator
from brain.travel.content_retrieval.service import TravelContentRetrievalService
from brain.travel.context_compiler.service import TravelContextCompiler
from brain.travel.context_pack import ContextPackBuilder
from brain.travel.decision_catalog.service import TravelDecisionCatalogService
from brain.travel.goal_store import TravelGoalStore
from brain.travel.intent_catalog import TRAVEL_INTENT_CATALOG, get_travel_intent
from brain.travel.mock_search import MockFlightSearch, MockHotelSearch
from brain.travel.models import TravelGoal
from brain.travel.orchestrator.service import TravelOrchestratorService
from brain.travel.planner import TravelConstraintChecker, TravelPlanScorer
from brain.travel.route_advisor import TravelRouteAdvisor
from brain.travel.scoring import flight_row, hotel_row
from brain.travel.trip_spec import TravelTripSpec, TripSpecTranslator
from brain.travel.turn_report import CompositionBlock, ConsiderationBlock, ToolCallTrace, TurnReport

logger = logging.getLogger(__name__)
_PROMPT_STORE = PromptStore(allow_overrides=False)


_BETWEEN_RE = re.compile(
    r"\b(?:between|midway from|halfway between)\s+([a-zA-Z .-]+?)\s+(?:and|to)\s+([a-zA-Z .-]+)\b",
    re.IGNORECASE,
)
_FROM_TO_RE = re.compile(r"\bfrom\s+([a-zA-Z .-]+?)\s+to\s+([a-zA-Z .-]+)\b", re.IGNORECASE)
_IATA_RE = re.compile(r"\b([a-zA-Z]{3})\b")
_BUDGET_RE = re.compile(
    r"(?:₹|inr\s*)\s*([0-9][0-9,]{2,})"
    r"|budget\s*(?:of|around|under)?\s*([0-9][0-9,]{2,})"
    r"|(?:under|below|upto|up to)\s*([0-9][0-9,]{2,})",
    re.IGNORECASE,
)
_STAR_RE = re.compile(r"\b([2-5])\s*[- ]?star\b", re.IGNORECASE)
_DAYS_RE = re.compile(r"\b([1-9]\d?)\s*day(?:s)?\b", re.IGNORECASE)
_IN_RE = re.compile(r"\bin\s+([a-zA-Z .-]{2,})\b", re.IGNORECASE)
_GOAL_ID_RE = re.compile(r"\b(goal_[a-z0-9]+)\b", re.IGNORECASE)
_PLAN_ID_RE = re.compile(r"\b(plan_[a-z0-9]+)\b", re.IGNORECASE)
_KNOWN_AIRPORT_CODES = {"del", "bom", "blr", "maa", "ccu", "hyd", "goi", "cok", "jai", "amd"}

_INTENT_PRECEDENCE = (
    "disruption_support",
    "booking_assistance",
    "policy_guidance",
    "midway_stay",
    "itinerary_builder",
    "hotel_search",
    "flight_search",
    "budget_split",
    "destination_discovery",
    "trip_plan",
)

_DESTINATION_LIBRARY: tuple[dict[str, Any], ...] = (
    {
        "city": "Goa",
        "country": "India",
        "themes": ("beach", "relax", "nightlife"),
        "trip_type": "leisure",
        "best_months": "October-March",
        "estimated_total_budget": 45000.0,
    },
    {
        "city": "Jaipur",
        "country": "India",
        "themes": ("culture", "heritage", "food"),
        "trip_type": "culture",
        "best_months": "October-March",
        "estimated_total_budget": 38000.0,
    },
    {
        "city": "Kochi",
        "country": "India",
        "themes": ("backwaters", "relax", "culture"),
        "trip_type": "leisure",
        "best_months": "September-March",
        "estimated_total_budget": 42000.0,
    },
    {
        "city": "Manali",
        "country": "India",
        "themes": ("mountains", "adventure", "nature"),
        "trip_type": "adventure",
        "best_months": "October-February",
        "estimated_total_budget": 36000.0,
    },
    {
        "city": "Rishikesh",
        "country": "India",
        "themes": ("adventure", "wellness", "spiritual"),
        "trip_type": "adventure",
        "best_months": "September-April",
        "estimated_total_budget": 30000.0,
    },
    {
        "city": "Bengaluru",
        "country": "India",
        "themes": ("city", "food", "workation"),
        "trip_type": "city",
        "best_months": "Year-round",
        "estimated_total_budget": 34000.0,
    },
)


def _safe_dates(date_start: str, date_end: str, duration_days: int = 0) -> tuple[str, str]:
    fallback_start = date.today()
    try:
        start = date.fromisoformat((date_start or "").strip()[:10])
    except ValueError:
        start = fallback_start

    # If duration_days is provided and no explicit end date, compute end from duration
    if duration_days > 0 and not (date_end or "").strip():
        end = start + timedelta(days=duration_days)
        return start.isoformat(), end.isoformat()

    try:
        end = date.fromisoformat((date_end or "").strip()[:10])
    except ValueError:
        end = start + timedelta(days=1)

    if end <= start:
        end = start + timedelta(days=1)
    return start.isoformat(), end.isoformat()


def _parse_budget(query: str, fallback: float) -> float:
    if fallback > 0:
        return float(fallback)
    matches = list(_BUDGET_RE.finditer(query or ""))
    if not matches:
        return 0.0
    match = matches[-1]
    value = match.group(1) or match.group(2) or match.group(3) or ""
    value = value.replace(",", "").strip()
    try:
        return float(value)
    except ValueError:
        return 0.0


def _parse_min_stars(query: str, fallback: int) -> int:
    if fallback > 0:
        return int(fallback)
    match = _STAR_RE.search(query or "")
    if not match:
        return 0
    try:
        return max(0, int(match.group(1)))
    except ValueError:
        return 0


def _extract_between_places(query: str) -> tuple[str, str] | None:
    match = _BETWEEN_RE.search(query or "")
    if not match:
        return None
    return match.group(1).strip(), match.group(2).strip()


def _extract_from_to_places(query: str) -> tuple[str, str] | None:
    match = _FROM_TO_RE.search(query or "")
    if not match:
        return None
    origin = match.group(1).strip()
    destination = match.group(2).strip()
    origin = re.split(
        r"\b(?:for|with|under|on|at|in|budget)\b", origin, maxsplit=1, flags=re.IGNORECASE
    )[0].strip()
    destination = re.split(
        r"\b(?:for|with|under|on|at|in|budget)\b",
        destination,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0].strip()
    return origin, destination


def _extract_iata_pair(query: str) -> tuple[str, str] | None:
    tokens: list[str] = []
    for match in _IATA_RE.finditer(query or ""):
        raw = match.group(1)
        lower = raw.lower()
        if raw.isupper() or lower in _KNOWN_AIRPORT_CODES:
            tokens.append(raw.upper())
    if len(tokens) < 2:
        return None
    return tokens[0], tokens[1]


def _normalize_place(value: str) -> str:
    token = str(value or "").strip()
    if len(token) == 3 and token.isalpha():
        return token.upper()
    return token


def _extract_location(query: str, fallback: str) -> str:
    if fallback.strip():
        return fallback.strip()
    match = _IN_RE.search(query or "")
    if not match:
        return ""
    location = match.group(1).strip()
    location = re.split(
        r"\b(?:for|with|under|between|near)\b", location, maxsplit=1, flags=re.IGNORECASE
    )[0]
    return location.strip()


def _extract_goal_plan_ids(query: str) -> tuple[str, str]:
    goal_match = _GOAL_ID_RE.search(query or "")
    plan_match = _PLAN_ID_RE.search(query or "")
    return (
        goal_match.group(1) if goal_match else "",
        plan_match.group(1) if plan_match else "",
    )


def _trip_days(check_in: str, check_out: str, *, fallback: int = 3) -> int:
    try:
        start = date.fromisoformat(check_in[:10])
        end = date.fromisoformat(check_out[:10])
        days = (end - start).days
        return max(1, min(14, days))
    except ValueError:
        return fallback


def _parse_llm_json(text: str) -> dict[str, Any]:
    raw = str(text or "").strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("\n", 1)[0]
    if raw.startswith("json"):
        raw = raw[4:].strip()
    return json.loads(raw)


@dataclass(frozen=True)
class _UserPrefs:
    direct_flights_only: bool = False
    refundable_only: bool = False
    seat_class: str = "economy"
    min_hotel_stars: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "direct_flights_only": self.direct_flights_only,
            "refundable_only": self.refundable_only,
            "seat_class": self.seat_class,
            "min_hotel_stars": self.min_hotel_stars,
        }


class TravelPocketAssistant:
    """Natural language travel assistant with intent-aware recommendation logic."""

    def __init__(
        self,
        db_path: Any,
        *,
        event_log: EventLog | None = None,
        web_search_client: Any | None = None,
        provider_name: str | None = None,
        model: str | None = None,
    ):
        settings = get_settings()
        # Use explicitly passed provider, fall back to settings, then "openai"
        resolved_provider = provider_name or (
            settings.resilience.providers[0] if settings.resilience.providers else "openai"
        )
        self.llm = make_provider(resolved_provider, model=model)

        self.goal_store = TravelGoalStore(db_path, event_log=event_log)
        self.route_advisor = TravelRouteAdvisor()
        self.flight_search = MockFlightSearch()
        self.hotel_search = MockHotelSearch()
        self.constraint_checker = TravelConstraintChecker()
        self.scorer = TravelPlanScorer()
        self.trip_spec_translator = TripSpecTranslator()
        self.context_pack_builder = ContextPackBuilder(db_path)
        self.context_compiler = TravelContextCompiler(db_path)
        self.content_retrieval = TravelContentRetrievalService(db_path)
        self.orchestrator = TravelOrchestratorService()
        self.decision_catalog = TravelDecisionCatalogService(db_path, event_log=event_log)
        self._db_path = db_path
        self._event_log = event_log
        self._web_search_client = web_search_client
        self.cognitive_coordinator = CognitiveTravelCoordinator(
            event_log=event_log,
            db_path=db_path,
            web_search_client=web_search_client,
            provider_name=resolved_provider,
            model=model,
        )

    def _classify_intent_llm(self, query: str) -> str:
        """Classify user query into a travel intent using LLM."""
        intents_desc = "\n".join(
            [f"- {i.intent_id}: {i.description}" for i in TRAVEL_INTENT_CATALOG]
        )

        try:
            runtime = generate_with_prompt(
                self.llm,
                prompt_store=_PROMPT_STORE,
                prompt_id="travel.assistant.intent",
                variables={"intents_desc": intents_desc, "query": query},
                tools=[],
                request_text=query,
                callsite="travel.assistant.intent",
                event_log=self._event_log,
            )
            data = _parse_llm_json(runtime.result.text or "")
            intent = data.get("intent")
            if intent in {i.intent_id for i in TRAVEL_INTENT_CATALOG}:
                return intent
        except Exception:
            pass
        return ""

    def _extract_entities_llm(self, query: str) -> dict[str, Any]:
        """Extract travel entities from query using LLM."""
        try:
            runtime = generate_with_prompt(
                self.llm,
                prompt_store=_PROMPT_STORE,
                prompt_id="travel.assistant.entities",
                variables={"today": date.today().isoformat(), "query": query},
                tools=[],
                request_text=query,
                callsite="travel.assistant.entities",
                event_log=self._event_log,
            )
            raw = _parse_llm_json(runtime.result.text or "")
            # Validate and coerce each field to expected types
            validated: dict[str, Any] = {}
            for str_key in (
                "origin",
                "destination",
                "date_start",
                "date_end",
                "destination_region",
                "hotel_style",
            ):
                v = raw.get(str_key)
                if v is not None:
                    validated[str_key] = str(v).strip() or None
            for num_key in ("budget_amount", "min_price_per_night", "max_price_per_night"):
                v = raw.get(num_key)
                if v is not None:
                    try:
                        validated[num_key] = float(v)
                    except (TypeError, ValueError):
                        logger.debug(
                            "travel.assistant: ignoring non-numeric %s=%r from LLM", num_key, v
                        )
            stars = raw.get("min_hotel_stars")
            if stars is not None:
                try:
                    validated["min_hotel_stars"] = max(0, min(5, int(float(stars))))
                except (TypeError, ValueError):
                    logger.debug(
                        "travel.assistant: ignoring invalid min_hotel_stars=%r from LLM", stars
                    )
            for int_key in ("duration_days", "travelers"):
                v = raw.get(int_key)
                if v is not None:
                    try:
                        validated[int_key] = max(1, int(float(v)))
                    except (TypeError, ValueError):
                        pass
            # destination_cities (list of strings)
            cities = raw.get("destination_cities")
            if isinstance(cities, list):
                validated["destination_cities"] = [str(c).strip() for c in cities if str(c).strip()]
            return validated
        except Exception as exc:
            logger.warning(
                "travel.assistant: LLM entity extraction failed for query=%r: %s", query[:80], exc
            )
            return {}

    def answer_query(
        self,
        *,
        query: str,
        origin: str = "",
        destination: str = "",
        date_start: str = "",
        date_end: str = "",
        budget_amount: float = 0.0,
        min_hotel_stars: int = 0,
        max_results: int = 5,
        kernel_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        text = str(query or "").strip()
        if not text:
            base = {
                "intent": "missing_query",
                "summary": "Please share your travel question so I can generate recommendations.",
                "recommendations": [],
                "confidence": 0.0,
                "assumptions": [],
                "follow_up_questions": ["What trip are you planning?"],
            }
            trip_spec = self.trip_spec_translator.translate(query="")
            context_pack = self.context_pack_builder.build(
                trip_spec,
                user_id="default",
                max_candidates=3,
                intent_id="missing_query",
            )
            return self._decorate(
                base,
                trip_spec=trip_spec,
                context_pack=context_pack,
                request_text=text,
                kernel_context=kernel_context,
            )

        prefs = self._load_user_prefs()
        pref_dict = prefs.to_dict()

        # 1. Try LLM Extraction first
        llm_entities = self._extract_entities_llm(text)

        # 2. Fallback/Augment with Regex/Heuristics
        budget = llm_entities.get("budget_amount") or _parse_budget(text, budget_amount)
        if isinstance(budget, (int, float)):
            budget = float(budget)
        else:
            budget = 0.0

        min_stars_val = llm_entities.get("min_hotel_stars") or _parse_min_stars(
            text, min_hotel_stars
        )
        star_floor = max(
            int(min_stars_val) if isinstance(min_stars_val, (int, float)) else 0,
            prefs.min_hotel_stars,
        )

        top_k = max(1, int(max_results))

        # Dates — use LLM-extracted duration_days when end date is absent
        ds = llm_entities.get("date_start") or date_start
        de = llm_entities.get("date_end") or date_end
        duration_days = int(llm_entities.get("duration_days") or 0)
        if duration_days <= 0:
            days_match = _DAYS_RE.search(text)
            if days_match:
                try:
                    duration_days = int(days_match.group(1))
                except ValueError:
                    pass
        check_in, check_out = _safe_dates(
            str(ds) if ds else "", str(de) if de else "", duration_days=duration_days
        )

        lowered = text.lower()

        # Origin/Destination strategy: LLM > Regex
        resolved_origin = _normalize_place(str(llm_entities.get("origin") or ""))
        resolved_destination = _normalize_place(str(llm_entities.get("destination") or ""))

        if not resolved_origin:
            route_places = _extract_from_to_places(text)
            between_places = _extract_between_places(text)
            iata_pair = _extract_iata_pair(text)
            resolved_origin = _normalize_place(
                origin.strip()
                or (route_places[0] if route_places else "")
                or (between_places[0] if between_places else "")
                or (iata_pair[0] if iata_pair else "")
            )

        if not resolved_destination:
            route_places = _extract_from_to_places(text)
            between_places = _extract_between_places(text)
            iata_pair = _extract_iata_pair(text)
            resolved_destination = _normalize_place(
                destination.strip()
                or (route_places[1] if route_places else "")
                or (between_places[1] if between_places else "")
                or (iata_pair[1] if iata_pair else "")
            )

        if self._looks_like_hotel_intent(lowered) and not resolved_destination:
            resolved_destination = _extract_location(text, destination)

        trip_spec = self.trip_spec_translator.translate(
            query=text,
            origin=resolved_origin,
            destination=resolved_destination,
            date_start=check_in,
            date_end=check_out,
            budget_amount=budget,
            min_hotel_stars=star_floor,
            user_preferences=pref_dict,
        )

        # LLM Classification
        intent_id = self._classify_intent_llm(text)
        intent_scores = {}  # Legacy scores not populated by LLM

        if not intent_id or intent_id == "clarification_needed":
            # Fallback to regex classification
            intent_id = self._classify_intent(
                text=lowered,
                origin=resolved_origin,
                destination=resolved_destination,
                trip_spec=trip_spec,
            )

        def _finalize(payload: dict[str, Any]) -> dict[str, Any]:
            effective_intent = str(payload.get("intent") or intent_id or "")
            runtime_candidates = self._runtime_candidates_from_payload(
                payload,
                intent_id=effective_intent,
            )
            context_pack = self.context_pack_builder.build(
                trip_spec,
                user_id="default",
                max_candidates=min(5, top_k),
                intent_id=effective_intent,
                runtime_candidates=runtime_candidates,
            )
            return self._decorate(
                payload,
                trip_spec=trip_spec,
                context_pack=context_pack,
                request_text=text,
                selected_intent=intent_id,
                intent_scores=intent_scores,
                kernel_context=kernel_context,
            )

        if intent_id == "midway_stay":
            if resolved_origin and resolved_destination:
                payload = self._answer_midway(
                    origin=resolved_origin,
                    destination=resolved_destination,
                    check_in=check_in,
                    check_out=check_out,
                    budget=budget,
                    min_stars=star_floor,
                    top_k=top_k,
                    prefs=prefs,
                )
            else:
                payload = self._missing_slot_response(
                    intent_id, ("origin", "destination"), pref_dict
                )
            return _finalize(payload)

        if intent_id == "hotel_search":
            location = _extract_location(text, resolved_destination)
            if location:
                payload = self._answer_hotels(
                    location=location,
                    check_in=check_in,
                    check_out=check_out,
                    budget=budget,
                    min_stars=star_floor,
                    top_k=top_k,
                    prefs=prefs,
                    trip_spec=trip_spec,
                )
            else:
                payload = self._missing_slot_response(intent_id, ("destination",), pref_dict)
            return _finalize(payload)

        if intent_id == "flight_search":
            if resolved_origin and resolved_destination:
                payload = self._answer_flights(
                    origin=resolved_origin,
                    destination=resolved_destination,
                    check_in=check_in,
                    budget=budget,
                    top_k=top_k,
                    prefs=prefs,
                    trip_spec=trip_spec,
                )
            else:
                payload = self._missing_slot_response(
                    intent_id, ("origin", "destination"), pref_dict
                )
            return _finalize(payload)

        if intent_id == "itinerary_builder":
            itinerary_destination = resolved_destination or _extract_location(text, "")
            if itinerary_destination:
                payload = self._answer_itinerary(
                    destination=itinerary_destination,
                    check_in=check_in,
                    check_out=check_out,
                    query=text,
                )
            else:
                payload = self._missing_slot_response(intent_id, ("destination",), pref_dict)
            return _finalize(payload)

        if intent_id == "destination_discovery":
            payload = self._answer_destination_discovery(query=text, budget=budget, top_k=top_k)
            return _finalize(payload)

        if intent_id == "budget_split":
            payload = self._answer_budget_split(
                query=text, budget=budget, check_in=check_in, check_out=check_out
            )
            return _finalize(payload)

        if intent_id == "policy_guidance":
            payload = self._answer_policy_guidance(query=text)
            return _finalize(payload)

        if intent_id == "disruption_support":
            payload = self._answer_disruption_support(query=text)
            return _finalize(payload)

        if intent_id == "booking_assistance":
            payload = self._answer_booking_assistance(query=text)
            return _finalize(payload)

        if resolved_origin and resolved_destination:
            payload = self._answer_trip_plan(
                origin=resolved_origin,
                destination=resolved_destination,
                check_in=check_in,
                check_out=check_out,
                budget=budget,
                top_k=top_k,
                prefs=prefs,
                trip_spec=trip_spec,
            )
            return _finalize(payload)

        payload = self._missing_slot_response(intent_id, ("origin", "destination"), pref_dict)
        return _finalize(payload)

    def answer_cognitive(
        self,
        *,
        query: str,
        origin: str = "",
        destination: str = "",
        date_start: str = "",
        date_end: str = "",
        budget_amount: float = 0.0,
        min_hotel_stars: int = 0,
        max_results: int = 5,
        session_id: str = "",
        include_runtime_diagnostics: bool = False,
        cognitive_deadline_s: float | None = None,
        kernel_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Multi-agent cognitive travel planning with Think → Plan → Act → Reflect loop.

        Dispatches specialized sub-agents concurrently to produce a
        higher-confidence, multi-perspective travel response.  Falls back
        to ``answer_query`` for empty input.
        """
        text = str(query or "").strip()
        if not text:
            return self.answer_query(
                query=query,
                origin=origin,
                destination=destination,
                date_start=date_start,
                date_end=date_end,
                budget_amount=budget_amount,
                min_hotel_stars=min_hotel_stars,
                max_results=max_results,
                kernel_context=kernel_context,
            )

        prefs = self._load_user_prefs()

        # LLM entity extraction for augmentation
        llm_entities = self._extract_entities_llm(text)
        resolved_origin = str(llm_entities.get("origin") or origin or "").strip()
        resolved_dest = str(llm_entities.get("destination") or destination or "").strip()
        ds = str(llm_entities.get("date_start") or date_start or "").strip()
        de = str(llm_entities.get("date_end") or date_end or "").strip()
        duration_days = int(llm_entities.get("duration_days") or 0)
        # Also try regex fallback for duration
        if duration_days <= 0:
            days_match = _DAYS_RE.search(text)
            if days_match:
                try:
                    duration_days = int(days_match.group(1))
                except ValueError:
                    pass
        check_in, check_out = _safe_dates(ds, de, duration_days=duration_days)
        budget = float(llm_entities.get("budget_amount") or 0) or _parse_budget(text, budget_amount)
        stars = int(llm_entities.get("min_hotel_stars") or 0) or _parse_min_stars(
            text, min_hotel_stars
        )
        stars = max(stars, prefs.min_hotel_stars)

        # Build preferences for sub-agents
        pref_dict: dict[str, Any] = prefs.to_dict()
        # Propagate hotel style and region info into preferences
        hotel_style = llm_entities.get("hotel_style")
        if hotel_style:
            pref_dict["hotel_style"] = hotel_style
        destination_region = llm_entities.get("destination_region")
        if destination_region:
            pref_dict["destination_region"] = destination_region
        destination_cities = llm_entities.get("destination_cities")
        if destination_cities:
            pref_dict["destination_cities"] = destination_cities

        # Run the cognitive coordinator
        cognitive_result = self.cognitive_coordinator.process(
            query=text,
            origin=_normalize_place(resolved_origin),
            destination=_normalize_place(resolved_dest),
            date_start=check_in,
            date_end=check_out,
            budget=budget,
            min_stars=stars,
            max_results=max(1, int(max_results)),
            preferences=pref_dict,
            constraints={
                k: v
                for k, v in {
                    "min_price_per_night": llm_entities.get("min_price_per_night"),
                    "max_price_per_night": llm_entities.get("max_price_per_night"),
                }.items()
                if v is not None
            },
            session_id=session_id or None,
            deadline_s=float(cognitive_deadline_s) if cognitive_deadline_s else 60.0,
        )

        # Build trip spec and semantic layers
        trip_spec = self.trip_spec_translator.translate(
            query=text,
            origin=_normalize_place(resolved_origin),
            destination=_normalize_place(resolved_dest),
            date_start=check_in,
            date_end=check_out,
            budget_amount=budget,
            min_hotel_stars=stars,
            user_preferences=pref_dict,
        )
        runtime_candidates = self._runtime_candidates_from_sub_agents(
            cognitive_result.sub_agent_outputs
        )
        context_pack = self.context_pack_builder.build(
            trip_spec,
            user_id="default",
            max_candidates=min(5, max_results),
            intent_id=cognitive_result.intent,
            runtime_candidates=runtime_candidates,
        )

        # Build response with cognitive trace
        payload = cognitive_result.to_dict()
        payload["trip_spec"] = trip_spec.to_dict()
        payload["context_pack"] = context_pack
        payload["applied_preferences"] = pref_dict

        # Semantic layers
        intent_info = get_travel_intent(cognitive_result.intent)
        payload["intent_details"] = intent_info.to_dict()

        min_hotel_rating = 0
        try:
            min_hotel_rating = int(float(trip_spec.preferences.get("hotel_rating_min", 0) or 0))
        except (TypeError, ValueError):
            min_hotel_rating = 0
        compiled_context = self.context_compiler.compile(
            user_id="default",
            session_id="travel_cognitive",
            request_text=text,
            channel="chat",
            locale="en-IN",
            intent_hint=intent_info.intent_id,
            origin=trip_spec.origin,
            destination=trip_spec.destination,
            date_start=trip_spec.dates.depart,
            date_end=trip_spec.dates.return_date,
            budget_amount=trip_spec.budget.total,
            min_hotel_stars=min_hotel_rating,
            retrieval_context=context_pack,
            trip_spec=trip_spec,
        )
        content_bundle = self.content_retrieval.retrieve(
            trip_spec=trip_spec,
            intent_id=intent_info.intent_id,
            top_k=5,
        )
        composition_plan = self.orchestrator.plan(
            intent_id=intent_info.intent_id,
            context_pack=compiled_context.to_dict(),
            content_bundle=content_bundle.to_dict(),
        )
        composition_execution = self.orchestrator.execute(
            plan=composition_plan,
            allow_side_effects=False,
        )
        payload["semantic_layers"] = {
            "content": content_bundle.to_dict(),
            "context": compiled_context.to_dict(),
            "composition": {
                "plan": composition_plan.to_dict(),
                "execution_preview": composition_execution.to_dict(),
            },
        }

        # Build TurnReport envelope for structured rendering
        turn_report = self._to_turn_report(
            cognitive_result,
            content_bundle=content_bundle,
            compiled_ctx=compiled_context,
            include_runtime_diagnostics=include_runtime_diagnostics,
        )
        payload["_turn_report"] = turn_report

        return payload

    def _decorate(
        self,
        payload: dict[str, Any],
        *,
        trip_spec: TravelTripSpec,
        context_pack: dict[str, Any],
        request_text: str,
        selected_intent: str | None = None,
        intent_scores: dict[str, int] | None = None,
        kernel_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        intent_id = str(payload.get("intent", "clarification_needed"))
        intent_info = get_travel_intent(intent_id)
        payload["intent"] = intent_info.intent_id
        payload["intent_details"] = intent_info.to_dict()
        if selected_intent:
            payload["selected_intent"] = selected_intent
        if intent_scores:
            payload["intent_scores"] = intent_scores
        payload["trip_spec"] = trip_spec.to_dict()
        payload["context_pack"] = context_pack
        min_hotel_rating = 0
        try:
            min_hotel_rating = int(float(trip_spec.preferences.get("hotel_rating_min", 0) or 0))
        except (TypeError, ValueError):
            min_hotel_rating = 0
        compiled_context = self.context_compiler.compile(
            user_id="default",
            session_id="travel_assistant",
            request_text=request_text,
            channel="chat",
            locale="en-IN",
            intent_hint=intent_info.intent_id,
            origin=trip_spec.origin,
            destination=trip_spec.destination,
            date_start=trip_spec.dates.depart,
            date_end=trip_spec.dates.return_date,
            budget_amount=trip_spec.budget.total,
            min_hotel_stars=min_hotel_rating,
            retrieval_context=context_pack,
            trip_spec=trip_spec,
        )
        content_bundle = self.content_retrieval.retrieve(
            trip_spec=trip_spec, intent_id=intent_info.intent_id, top_k=5
        )
        composition_plan = self.orchestrator.plan(
            intent_id=intent_info.intent_id,
            context_pack=compiled_context.to_dict(),
            content_bundle=content_bundle.to_dict(),
        )
        composition_execution = self.orchestrator.execute(
            plan=composition_plan, allow_side_effects=False
        )
        candidates = self._decision_candidates(payload.get("recommendations", []))
        lineage_override = None
        if kernel_context:
            lineage_override = {
                k: v for k, v in kernel_context.items() if k in ("run_id", "trace_id", "session_id")
            }
        decision_record = None
        if candidates:
            decision_record = self.decision_catalog.rank_and_record(
                decision_type=f"{intent_info.intent_id}.ranking",
                intent_id=intent_info.intent_id,
                context_features=[
                    f"context_confidence={compiled_context.quality.confidence:.3f}",
                    f"content_confidence={content_bundle.confidence:.3f}",
                    f"candidate_count={len(candidates)}",
                ],
                candidates=candidates,
                constraints_applied=list(trip_spec.hard),
                experiment={"name": "travel_semantic_runtime_v1", "bucket": "A"},
                top_k=min(3, len(candidates)),
                lineage_override=lineage_override,
            )
        payload["semantic_layers"] = {
            "content": content_bundle.to_dict(),
            "context": compiled_context.to_dict(),
            "composition": {
                "plan": composition_plan.to_dict(),
                "execution_preview": composition_execution.to_dict(),
            },
            "consideration": decision_record.to_dict() if decision_record else None,
        }
        if not payload.get("follow_up_questions"):
            payload["follow_up_questions"] = list(intent_info.follow_up_questions)
        return payload

    @staticmethod
    def _decision_candidates(recommendations: Any) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        if not isinstance(recommendations, list):
            return rows
        for idx, item in enumerate(recommendations):
            if not isinstance(item, dict):
                continue
            candidate_id = (
                str(item.get("hotel_id"))
                or str(item.get("flight_id"))
                or str(item.get("plan_id"))
                or str(item.get("candidate_id"))
                or f"cand_{idx + 1}"
            )
            score = item.get("overall_score", item.get("score", item.get("adjusted_score", 0.0)))
            rows.append(
                {
                    "candidate_id": candidate_id,
                    "score": score,
                    **item,
                }
            )
        return rows

    @staticmethod
    def _runtime_candidates_from_payload(
        payload: dict[str, Any],
        *,
        intent_id: str = "",
    ) -> dict[str, list[dict[str, Any]]]:
        runtime: dict[str, list[dict[str, Any]]] = {"flights": [], "hotels": []}
        if not isinstance(payload, dict):
            return runtime

        if isinstance(payload.get("flights"), list):
            runtime["flights"] = [row for row in payload["flights"] if isinstance(row, dict)]
        if isinstance(payload.get("hotels"), list):
            runtime["hotels"] = [row for row in payload["hotels"] if isinstance(row, dict)]

        recs = payload.get("recommendations")
        if not isinstance(recs, list):
            return runtime
        rec_rows = [row for row in recs if isinstance(row, dict)]
        token = str(intent_id or payload.get("intent") or "").strip().lower()
        if token == "flight_search" and not runtime["flights"]:
            runtime["flights"] = rec_rows
        elif token == "hotel_search" and not runtime["hotels"]:
            runtime["hotels"] = rec_rows
        elif token == "trip_plan":
            if not runtime["flights"]:
                runtime["flights"] = [
                    row.get("flight") for row in rec_rows if isinstance(row.get("flight"), dict)
                ]
            if not runtime["hotels"]:
                runtime["hotels"] = [
                    row.get("hotel") for row in rec_rows if isinstance(row.get("hotel"), dict)
                ]
        return runtime

    @staticmethod
    def _runtime_candidates_from_sub_agents(
        sub_agent_outputs: dict[str, dict[str, Any]],
    ) -> dict[str, list[dict[str, Any]]]:
        runtime: dict[str, list[dict[str, Any]]] = {"flights": [], "hotels": []}
        if not isinstance(sub_agent_outputs, dict):
            return runtime
        for agent_name, row in sub_agent_outputs.items():
            if not isinstance(row, dict):
                continue
            data = row.get("data", {})
            payload = data if isinstance(data, dict) else {}
            if str(agent_name).startswith("flight_researcher"):
                flights = payload.get("flights")
                if isinstance(flights, list):
                    runtime["flights"].extend(item for item in flights if isinstance(item, dict))
            elif str(agent_name).startswith("hotel_researcher"):
                hotels = payload.get("hotels")
                if isinstance(hotels, list):
                    runtime["hotels"].extend(item for item in hotels if isinstance(item, dict))
        return runtime

    def _to_turn_report(
        self,
        cognitive_result: Any,  # CognitiveResult
        *,
        content_bundle: Any | None = None,  # ContentBundle
        compiled_ctx: Any | None = None,  # CompiledContextPack
        decision_records: list[dict] | None = None,
        run_id: str = "",
        latency_ms: int = 0,
        include_runtime_diagnostics: bool = False,
    ) -> TurnReport:
        """Build a TurnReport from a CognitiveResult + optional 4-C layer objects."""
        tool_trace = TravelPocketAssistant._build_tool_trace(cognitive_result.sub_agent_outputs)
        verifier: list[dict[str, Any]] = []
        if include_runtime_diagnostics:
            services = TravelPocketAssistant._diagnostic_services_for_turn(
                cognitive_result.intent,
                cognitive_result.sub_agent_outputs,
            )
            verifier = TravelPocketAssistant._collect_mcp_endpoint_status(services)

        comp: CompositionBlock | None = None
        if cognitive_result.cognitive_trace or tool_trace or verifier:
            ct = cognitive_result.cognitive_trace
            plan_dict: dict | None = None
            phases: list[dict[str, Any]] = []
            if ct is not None and ct.phases:
                plan_phase = next((p for p in ct.phases if p.phase == "plan"), None)
                if plan_phase:
                    plan_dict = plan_phase.data.get("execution_plan")
                phases = [p.to_dict() for p in ct.phases]
            comp = CompositionBlock(
                plan=plan_dict,
                tool_trace=tool_trace,
                verifier=verifier,
                phases=phases,
            )

        consid = ConsiderationBlock(
            decisions=decision_records or [],
            applied_preferences=dict(cognitive_result.applied_preferences),
        )

        return TurnReport(
            final_answer=cognitive_result.summary,
            intent=cognitive_result.intent,
            confidence=cognitive_result.confidence,
            recommendations=cognitive_result.recommendations,
            follow_up_questions=cognitive_result.follow_up_questions,
            sub_agent_outputs=cognitive_result.sub_agent_outputs,
            content=content_bundle.to_dict() if content_bundle is not None else None,
            context=compiled_ctx.to_dict() if compiled_ctx is not None else None,
            composition=comp,
            consideration=consid,
            meta={
                "run_id": run_id,
                "latency_ms": latency_ms,
                "model": getattr(self, "_model_name", ""),
            },
        )

    @staticmethod
    def _build_tool_trace(sub_agent_outputs: dict[str, dict[str, Any]]) -> list[ToolCallTrace]:
        traces: list[ToolCallTrace] = []
        if not isinstance(sub_agent_outputs, dict):
            return traces
        for agent_name in sorted(sub_agent_outputs):
            row = sub_agent_outputs.get(agent_name, {})
            if not isinstance(row, dict):
                continue
            status = str(row.get("status", "")).strip().lower()
            confidence = float(row.get("confidence", 0) or 0.0)
            data = row.get("data", {})
            payload = data if isinstance(data, dict) else {}
            tool_name = TravelPocketAssistant._infer_tool_name(agent_name, payload)
            output_payload: dict[str, Any] = {
                "agent": agent_name,
                "status": status or "unknown",
                "confidence": round(confidence, 3),
            }
            source = str(payload.get("source", "")).strip()
            if source:
                output_payload["source"] = source
            if isinstance(payload.get("flights"), list):
                output_payload["result_count"] = len(payload["flights"])
            elif isinstance(payload.get("hotels"), list):
                output_payload["result_count"] = len(payload["hotels"])
            elif isinstance(payload.get("plans"), list):
                output_payload["result_count"] = len(payload["plans"])

            error = None
            if status and status != "ok":
                error = str(row.get("reasoning", "")).strip()[:200] or None

            traces.append(
                ToolCallTrace(
                    tool=tool_name,
                    input={"agent": agent_name},
                    output=output_payload,
                    ok=(status == "ok"),
                    error=error,
                )
            )
        return traces

    @staticmethod
    def _infer_tool_name(agent_name: str, payload: dict[str, Any]) -> str:
        if agent_name.startswith("flight_researcher"):
            source = str(payload.get("source", ""))
            if source.startswith("flights_mcp"):
                return "flights_mcp.search_flights"
            return "mock_flight_search.search"
        if agent_name.startswith("hotel_researcher"):
            source = str(payload.get("source", ""))
            if source.startswith("hotels_mcp"):
                return "hotels_mcp.hotel_search_mcp"
            return "mock_hotel_search.search"
        if agent_name.startswith("route_researcher"):
            return "route_advisor.recommend_midway_stays"
        if agent_name.startswith("web_verifier"):
            return "web_search.search"
        if agent_name.startswith("plan_combiner"):
            return "plan_combiner.rank_combinations"
        if agent_name.startswith("budget_optimizer"):
            return "budget_optimizer.allocate_budget"
        if agent_name.startswith("risk_assessor"):
            return "risk_assessor.evaluate"
        if agent_name.startswith("intent_analyzer"):
            return "intent_analyzer.classify"
        return f"agent.{agent_name}"

    @staticmethod
    def _diagnostic_services_for_turn(
        intent: str,
        sub_agent_outputs: dict[str, dict[str, Any]],
    ) -> tuple[str, ...]:
        services: set[str] = set()
        if isinstance(sub_agent_outputs, dict):
            for agent_name, row in sub_agent_outputs.items():
                if str(agent_name).startswith("flight_researcher"):
                    services.add("flights")
                    continue
                if str(agent_name).startswith("hotel_researcher"):
                    services.add("hotels")
                    continue
                if isinstance(row, dict):
                    data = row.get("data", {})
                    payload = data if isinstance(data, dict) else {}
                    source = str(payload.get("source", "")).lower()
                    if source.startswith("flights_mcp"):
                        services.add("flights")
                    elif source.startswith("hotels_mcp"):
                        services.add("hotels")

        if not services:
            token = str(intent or "").strip().lower()
            if token == "flight_search":
                services.add("flights")
            elif token == "hotel_search":
                services.add("hotels")
            elif token in {"trip_plan", "compound"}:
                services.update({"flights", "hotels"})

        if not services:
            services.update({"flights", "hotels"})
        return tuple(sorted(services))

    @staticmethod
    def _collect_mcp_endpoint_status(
        service_names: tuple[str, ...] | None = None,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        requested = service_names or ("flights", "hotels")
        services = [name for name in requested if name in {"flights", "hotels"}]
        if not services:
            services = ["flights", "hotels"]
        for service_name in services:
            if service_name == "flights":
                try:
                    from brain.travel.flights_mcp import FlightsMCPClient

                    client = FlightsMCPClient.from_config()
                except Exception as exc:  # pragma: no cover - defensive
                    rows.append(
                        {
                            "service": service_name,
                            "endpoint": "",
                            "available": False,
                            "error": str(exc)[:200],
                        }
                    )
                    continue
            else:
                try:
                    from brain.travel.hotels_mcp import HotelsMCPClient

                    client = HotelsMCPClient.from_config()
                except Exception as exc:  # pragma: no cover - defensive
                    rows.append(
                        {
                            "service": service_name,
                            "endpoint": "",
                            "available": False,
                            "error": str(exc)[:200],
                        }
                    )
                    continue

            endpoint = str(getattr(client, "_base_url", "")).strip()
            try:
                available = bool(client.is_available())
                rows.append(
                    {
                        "service": service_name,
                        "endpoint": endpoint,
                        "available": available,
                    }
                )
            except Exception as exc:
                rows.append(
                    {
                        "service": service_name,
                        "endpoint": endpoint,
                        "available": False,
                        "error": str(exc)[:200],
                    }
                )
        return rows

    def _missing_slot_response(
        self,
        intent_id: str,
        missing_slots: tuple[str, ...],
        applied_preferences: dict[str, Any],
    ) -> dict[str, Any]:
        readable = ", ".join(missing_slots)
        return {
            "intent": "clarification_needed",
            "summary": f"I can handle {intent_id}, but I still need: {readable}.",
            "recommendations": [],
            "confidence": 0.35,
            "assumptions": [f"Missing required slots for {intent_id}: {readable}."],
            "follow_up_questions": [
                "Can you share origin and destination?",
                "What dates and budget should I use?",
            ],
            "applied_preferences": applied_preferences,
            "target_intent": intent_id,
        }

    @staticmethod
    def _looks_like_midway_intent(text: str) -> bool:
        return any(
            token in text for token in ("midway", "halfway", "between", "road trip", "stopover")
        )

    @staticmethod
    def _looks_like_hotel_intent(text: str) -> bool:
        return any(token in text for token in ("hotel", "stay", "accommodation", "resort"))

    def _classify_intent(
        self,
        *,
        text: str,
        origin: str,
        destination: str,
        trip_spec: TravelTripSpec,
    ) -> str:
        scores: dict[str, int] = {}
        for intent in TRAVEL_INTENT_CATALOG:
            if not intent.trigger_keywords:
                continue
            score = sum(1 for kw in intent.trigger_keywords if kw in text)
            if score:
                scores[intent.intent_id] = score

        if origin and destination:
            scores["trip_plan"] = scores.get("trip_plan", 0) + 2
        if trip_spec.preferences.get("direct_flights_only"):
            scores["flight_search"] = scores.get("flight_search", 0) + 1
        if "plan" in text and ("trip" in text or "itinerary" in text):
            scores["trip_plan"] = scores.get("trip_plan", 0) + 1
        if any(token in text for token in ("flight", "airfare", "airline", "fare", "ticket")):
            scores["flight_search"] = scores.get("flight_search", 0) + 2
        if any(
            token in text for token in ("hotel", "stay", "accommodation", "resort", "where to stay")
        ):
            scores["hotel_search"] = scores.get("hotel_search", 0) + 2
            scores["trip_plan"] = scores.get("trip_plan", 0) + 1
        if self._looks_like_midway_intent(text):
            # Midway asks often include "hotel", so add an explicit boost.
            scores["midway_stay"] = scores.get("midway_stay", 0) + 3
        # When both flights and hotels are mentioned, prefer trip_plan
        if scores.get("flight_search", 0) > 0 and scores.get("hotel_search", 0) > 0:
            scores["trip_plan"] = scores.get("trip_plan", 0) + 2
        if any(token in text for token in ("itinerary", "day plan", "things to do", "what to do")):
            scores["itinerary_builder"] = scores.get("itinerary_builder", 0) + 2
        if any(token in text for token in ("book", "reserve", "ticket now", "confirm booking")):
            scores["booking_assistance"] = scores.get("booking_assistance", 0) + 2
        if any(
            token in text
            for token in ("cancelled", "delayed", "missed connection", "disruption", "rebook")
        ):
            scores["disruption_support"] = scores.get("disruption_support", 0) + 2
        if any(
            token in text for token in ("visa", "refund", "baggage", "cancellation policy", "rules")
        ):
            scores["policy_guidance"] = scores.get("policy_guidance", 0) + 1

        if not scores:
            return "trip_plan" if origin and destination else "clarification_needed"

        top_score = max(scores.values())
        tied = [intent for intent, score in scores.items() if score == top_score]
        for pref in _INTENT_PRECEDENCE:
            if pref in tied:
                return pref
        return tied[0]

    def _load_user_prefs(self) -> _UserPrefs:
        prefs = self.goal_store.list_preferences(user_id="default")
        values: dict[tuple[str, str], str] = {}
        for pref in prefs:
            values[(pref.category, pref.key)] = str(pref.value)
        return _UserPrefs(
            direct_flights_only=values.get(("flight", "direct_flights_only"), "").lower()
            in {"1", "true", "yes"},
            refundable_only=values.get(("general", "refundable_only"), "").lower()
            in {"1", "true", "yes"},
            seat_class=values.get(("flight", "seat_class"), "economy") or "economy",
            min_hotel_stars=int(values.get(("hotel", "min_hotel_stars"), "0") or 0),
        )

    def _answer_midway(
        self,
        *,
        origin: str,
        destination: str,
        check_in: str,
        check_out: str,
        budget: float,
        min_stars: int,
        top_k: int,
        prefs: _UserPrefs,
    ) -> dict[str, Any]:
        result = self.route_advisor.recommend_midway_stays(
            origin=origin,
            destination=destination,
            date_start=check_in,
            date_end=check_out,
            budget_amount=budget,
            min_hotel_stars=min_stars,
            max_results=top_k,
        )
        options = list(result.get("options", []))
        confidence = 0.9 if options else 0.3
        summary = (
            f"Top midpoint stays for {origin} -> {destination} across {result.get('corridor') or 'known corridors'}."  # noqa: E501
            if options
            else str(result.get("message") or "No midpoint options found.")
        )
        return {
            "intent": "midway_stay",
            "summary": summary,
            "recommendations": options,
            "confidence": confidence,
            "assumptions": [
                f"Check-in/check-out normalized to {check_in} -> {check_out}.",
                "Road-time estimates are corridor heuristics.",
            ],
            "follow_up_questions": [
                "Do you prefer city convenience or resort-style stopovers?",
                "Should I optimize for fastest split or best hotel quality?",
            ],
            "applied_preferences": prefs.to_dict(),
            "corridor": result.get("corridor"),
            "supported_corridors": result.get("supported_corridors", []),
        }

    def _answer_hotels(
        self,
        *,
        location: str,
        check_in: str,
        check_out: str,
        budget: float,
        min_stars: int,
        top_k: int,
        prefs: _UserPrefs,
        trip_spec: Any = None,
    ) -> dict[str, Any]:
        hotels_mcp = self._search_hotels_mcp(location, check_in, check_out)
        is_live = bool(hotels_mcp)  # True only if MCP returned non-empty results
        hotels = hotels_mcp if is_live else self.hotel_search.search(location, check_in, check_out)
        traveler_profile = ""
        if trip_spec is not None:
            traveler_profile = str(trip_spec.preferences.get("traveler_profile", "") or "")
        ranked: list[dict[str, Any]] = []
        for hotel in hotels:
            if min_stars > 0 and hotel.stars < min_stars:
                continue
            if budget > 0 and hotel.total_price > budget:
                continue
            if prefs.refundable_only and not hotel.refundable:
                continue
            row = hotel_row(hotel, budget=budget, traveler_profile=traveler_profile)
            ranked.append(row)
        ranked.sort(key=lambda row: row["overall_score"], reverse=True)
        return {
            "intent": "hotel_search",
            "summary": f"Ranked hotel options for {location}.",
            "recommendations": ranked[:top_k],
            "confidence": 0.88 if (ranked and is_live) else (0.86 if ranked else 0.4),
            "assumptions": (
                [f"Date window normalized to {check_in} -> {check_out}."]
                if is_live
                else [
                    f"Date window normalized to {check_in} -> {check_out}.",
                    "Hotel options are model-generated previews.",
                ]
            ),
            "follow_up_questions": [
                "Should I optimize for luxury, budget, or refund flexibility?",
                "Do you want family-friendly amenities prioritized?",
            ],
            "applied_preferences": prefs.to_dict(),
        }

    def _search_hotels_mcp(self, location: str, check_in: str, check_out: str) -> list[Any] | None:
        """Search hotels via Hotels MCP. Returns None if MCP is unavailable."""
        try:
            from brain.travel.hotels_mcp import HotelsMCPClient
        except ImportError:
            return None

        client = HotelsMCPClient.from_config()
        if not client.is_available():
            return None

        result = client.search_hotels(
            city=location,
            rephrased_query=f"hotels in {location}",
            check_in=check_in,
            check_out=check_out,
        )
        hotels = HotelsMCPClient.parse_search_response(
            result, city=location, check_in=check_in, check_out=check_out
        )
        return hotels if hotels is not None else []

    def _search_flights_mcp(
        self, origin: str, destination: str, date_start: str, seat_class: str
    ) -> list[Any] | None:
        try:
            from brain.travel.flights_mcp import FlightsMCPClient
        except ImportError:
            return None

        client = FlightsMCPClient.from_config()
        if not client.is_available():
            return None

        cabin_map = {"economy": "E", "premium_economy": "PE", "business": "B", "first": "F"}
        cabin_class = cabin_map.get(seat_class.lower(), "E")

        intent = f"{origin}-{destination}-{date_start.replace('-', '')}"
        import uuid

        result = client.search_flights(
            session_id=f"assistant_{uuid.uuid4().hex[:8]}",
            user_id="secondbrain",
            user_query=f"{origin} to {destination} on {date_start}",
            intent=intent,
            cabin_class=cabin_class,
        )
        if not result.ok:
            return []

        import json as _json

        output = result.output or {}
        content = output.get("content") or []
        if not content:
            return []

        text_payload = content[0].get("text", "{}") if isinstance(content[0], dict) else "{}"
        try:
            parsed = _json.loads(text_payload)
        except (ValueError, TypeError):
            return []

        if "ERROR" in str(parsed.get("status", "")):
            # Distinguish between unavailable and empty
            return []

        flight_data = parsed.get("data", {})
        flight_texts: list[str] = flight_data.get("resource_context_data", [])
        if not flight_texts or not isinstance(flight_texts, list):
            return []

        import re as _re

        from brain.travel.models import FlightSearchResult

        results = []
        for i, text in enumerate(flight_texts):
            if not isinstance(text, str):
                continue

            parts = [p.strip() for p in text.split(" || ")]
            flight_part = parts[0] if parts else ""
            fare_part = next((p for p in parts if p.startswith("FARE:")), "")

            airline = ""
            m = _re.match(r"FLIGHT:\s*(.+?)\s+(\S+-\S+):", flight_part)
            if m:
                airline = m.group(1)

            price = 0.0
            price_match = _re.search(r"[\u20B9₹$]?\s*([\d,]+(?:\.\d+)?)\s*per\s*adult", fare_part)
            if price_match:
                price = float(price_match.group(1).replace(",", ""))

            dep_match = _re.search(r"Departs?\s+(\S+\s+\S+)", flight_part)
            arr_match = _re.search(r"Arrives?\s+(\S+\s+\S+)", flight_part)
            departure = dep_match.group(1) if dep_match else ""
            arrival = arr_match.group(1) if arr_match else ""

            dur_match = _re.search(r"Duration\s+([\dh\s]+\d+m)", flight_part)
            duration_str = dur_match.group(1) if dur_match else ""
            duration_minutes = 0
            if duration_str:
                h_match = _re.search(r"(\d+)h", duration_str)
                m_match = _re.search(r"(\d+)m", duration_str)
                duration_minutes = int(h_match.group(1)) * 60 if h_match else 0
                duration_minutes += int(m_match.group(1)) if m_match else 0

            segments = flight_part.split(" | ")
            stops = max(0, len(segments) - 1)
            refundable = "refundable" in text.lower() and "non-refundable" not in text.lower()

            if not airline and not price:
                continue

            results.append(
                FlightSearchResult(
                    flight_id=f"mcp_{i}",
                    airline=airline,
                    origin=origin,
                    destination=destination,
                    departure=departure,
                    arrival=arrival,
                    duration_minutes=duration_minutes,
                    stops=stops,
                    seat_class=seat_class,
                    price=price,
                    currency="INR",
                    refundable=refundable,
                )
            )

        return results

    def _answer_flights(
        self,
        *,
        origin: str,
        destination: str,
        check_in: str,
        budget: float,
        top_k: int,
        prefs: _UserPrefs,
        trip_spec: TravelTripSpec | None = None,
    ) -> dict[str, Any]:
        seat_class = prefs.seat_class
        if trip_spec is not None:
            seat_pref = trip_spec.preferences.get("seat_class")
            if isinstance(seat_pref, str) and seat_pref.strip():
                seat_class = seat_pref.strip()

        flights = self._search_flights_mcp(origin, destination, check_in, seat_class=seat_class)
        is_live = True
        if not flights:
            flights = self.flight_search.search(
                origin, destination, check_in, seat_class=seat_class
            )
            is_live = False
        ranked: list[dict[str, Any]] = []
        max_price = max((flight.price for flight in flights), default=1.0)
        for flight in flights:
            if prefs.direct_flights_only and flight.stops > 0:
                continue
            if prefs.refundable_only and not flight.refundable:
                continue
            if budget > 0 and flight.price > budget:
                continue
            row = flight_row(flight, max_price=max_price)
            ranked.append(row)
        ranked.sort(key=lambda row: row["overall_score"], reverse=True)
        return {
            "intent": "flight_search",
            "summary": f"Ranked flight options for {origin} -> {destination}.",
            "recommendations": ranked[:top_k],
            "confidence": 0.84 if ranked else 0.35,
            "assumptions": [] if is_live else ["Flight options are model-generated previews."],
            "follow_up_questions": [
                "Should I prioritize shortest travel time or lower price?",
                "Do you want fully refundable-only flights?",
            ],
            "applied_preferences": prefs.to_dict(),
        }

    def _answer_itinerary(
        self, *, destination: str, check_in: str, check_out: str, query: str
    ) -> dict[str, Any]:
        requested_days = 0
        days_match = _DAYS_RE.search(query or "")
        if days_match:
            try:
                requested_days = int(days_match.group(1))
            except ValueError:
                requested_days = 0
        days = max(1, min(14, requested_days or _trip_days(check_in, check_out, fallback=3)))
        theme = "balanced"
        lowered = query.lower()
        if "relax" in lowered or "leisure" in lowered:
            theme = "relaxed"
        elif "adventure" in lowered or "packed" in lowered:
            theme = "activity_packed"

        plan: list[dict[str, Any]] = []
        for idx in range(days):
            day_no = idx + 1
            if theme == "relaxed":
                morning = "Late breakfast and slow start"
                afternoon = "Light local exploration and cafe stop"
                evening = "Sunset walk and early dinner"
            elif theme == "activity_packed":
                morning = "Early landmark/activity block"
                afternoon = "Second attraction + local lunch"
                evening = "Experiential activity and market run"
            else:
                morning = "Core attraction visit"
                afternoon = "Neighborhood exploration + lunch"
                evening = "Cultural/food experience"
            plan.append(
                {
                    "day": day_no,
                    "morning": f"{morning} in {destination}",
                    "afternoon": f"{afternoon} in {destination}",
                    "evening": f"{evening} in {destination}",
                    "pace": theme,
                }
            )

        return {
            "intent": "itinerary_builder",
            "summary": f"Built a {days}-day {theme.replace('_', ' ')} itinerary for {destination}.",
            "recommendations": plan,
            "confidence": 0.78,
            "assumptions": [
                "Itinerary is a planning template and should be aligned with opening hours and live availability.",  # noqa: E501
            ],
            "follow_up_questions": [
                "Should I include family/kids-friendly activities only?",
                "Do you want restaurant and commute buffers added?",
            ],
            "applied_preferences": {},
        }

    def _answer_destination_discovery(
        self, *, query: str, budget: float, top_k: int
    ) -> dict[str, Any]:
        lowered = query.lower()
        theme_tokens = (
            ("beach", "beach"),
            ("mountain", "mountains"),
            ("hill", "mountains"),
            ("culture", "culture"),
            ("adventure", "adventure"),
            ("spiritual", "spiritual"),
            ("city", "city"),
            ("workation", "workation"),
        )
        desired_themes = {canon for token, canon in theme_tokens if token in lowered}

        options: list[dict[str, Any]] = []
        for row in _DESTINATION_LIBRARY:
            theme_overlap = len(desired_themes.intersection(set(row["themes"])))
            budget_fit = 0.7
            if budget > 0:
                budget_fit = max(
                    0.0, 1.0 - (float(row["estimated_total_budget"]) / max(budget, 1.0))
                )
            score = (0.6 * min(1.0, theme_overlap)) + (0.4 * budget_fit)
            options.append(
                {
                    "city": row["city"],
                    "country": row["country"],
                    "themes": list(row["themes"]),
                    "trip_type": row["trip_type"],
                    "best_months": row["best_months"],
                    "estimated_total_budget": row["estimated_total_budget"],
                    "currency": "INR",
                    "overall_score": round(score, 4),
                    "rationale": (
                        f"{row['city']} aligns with {', '.join(row['themes'])} and typically needs "
                        f"INR {row['estimated_total_budget']:.0f}."
                    ),
                }
            )
        options.sort(key=lambda item: item["overall_score"], reverse=True)
        return {
            "intent": "destination_discovery",
            "summary": "Recommended destination shortlist based on your style and budget signal.",
            "recommendations": options[:top_k],
            "confidence": 0.74,
            "assumptions": [
                "Destination suggestions are heuristic and should be validated for live availability and seasonality.",  # noqa: E501
            ],
            "follow_up_questions": [
                "Should I shortlist only domestic or include international options too?",
                "Do you prefer less travel time or more unique experiences?",
            ],
            "applied_preferences": {},
        }

    def _answer_budget_split(
        self, *, query: str, budget: float, check_in: str, check_out: str
    ) -> dict[str, Any]:
        total_budget = budget if budget > 0 else 50000.0
        days = _trip_days(check_in, check_out, fallback=4)
        lowered = query.lower()
        is_road_trip = any(token in lowered for token in ("road trip", "drive", "self drive"))
        if is_road_trip:
            split = {
                "transport_fuel_tolls": 0.25,
                "hotel_stay": 0.45,
                "food": 0.12,
                "activities": 0.10,
                "buffer": 0.08,
            }
        else:
            split = {
                "flights": 0.35,
                "hotel_stay": 0.40,
                "local_transport": 0.07,
                "food": 0.08,
                "activities": 0.07,
                "buffer": 0.03,
            }

        rows = []
        for bucket, pct in split.items():
            rows.append(
                {
                    "bucket": bucket,
                    "share_percent": round(pct * 100, 1),
                    "amount": round(total_budget * pct, 2),
                    "currency": "INR",
                    "amount_per_day": round((total_budget * pct) / max(days, 1), 2),
                }
            )
        assumptions = [
            "Budget split uses heuristic percentages and should be tuned to route and comfort level."  # noqa: E501
        ]
        if budget <= 0:
            assumptions.append("Default total budget INR 50000 used when budget was not provided.")

        return {
            "intent": "budget_split",
            "summary": f"Suggested budget split for a {days}-day trip (total INR {total_budget:.0f}).",  # noqa: E501
            "recommendations": rows,
            "confidence": 0.8 if budget > 0 else 0.58,
            "assumptions": assumptions,
            "follow_up_questions": [
                "Should I rebalance this toward comfort or toward savings?",
                "Do you want a strict cap for flights and hotels separately?",
            ],
            "applied_preferences": {},
        }

    def _answer_policy_guidance(self, *, query: str) -> dict[str, Any]:
        lowered = query.lower()
        topics: list[dict[str, str]] = []
        if "refund" in lowered or "cancel" in lowered:
            topics.append(
                {
                    "topic": "refund_and_cancellation",
                    "guidance": "Prefer refundable fares and verify cancellation windows before payment.",  # noqa: E501
                    "risk_level": "medium",
                    "next_step": "Compare refund penalty and cut-off times across shortlisted options.",  # noqa: E501
                }
            )
        if "baggage" in lowered:
            topics.append(
                {
                    "topic": "baggage_policy",
                    "guidance": "Baggage allowance differs by fare family; verify cabin and check-in limits.",  # noqa: E501
                    "risk_level": "medium",
                    "next_step": "Confirm included baggage before selecting the lowest fare.",
                }
            )
        if "visa" in lowered or "passport" in lowered:
            topics.append(
                {
                    "topic": "visa_requirements",
                    "guidance": "Transit and destination entry requirements depend on nationality and routing.",  # noqa: E501
                    "risk_level": "high",
                    "next_step": "Validate official consular guidance before finalizing tickets.",
                }
            )
        if not topics:
            topics = [
                {
                    "topic": "policy_checklist",
                    "guidance": "Validate refundability, baggage, check-in windows, and ID/visa requirements.",  # noqa: E501
                    "risk_level": "medium",
                    "next_step": "Run a final policy checklist before booking.",
                }
            ]
        return {
            "intent": "policy_guidance",
            "summary": "Policy-sensitive guidance prepared for safer travel decisions.",
            "recommendations": topics,
            "confidence": 0.72,
            "assumptions": [
                "Rules vary by provider; always verify latest official policy before booking."
            ],
            "follow_up_questions": [
                "Should I generate a provider-by-provider policy checklist?",
                "Do you want refundable-only filtering applied now?",
            ],
            "applied_preferences": {},
        }

    def _answer_disruption_support(self, *, query: str) -> dict[str, Any]:
        lowered = query.lower()
        if "cancel" in lowered:
            scenario = "cancellation"
            checklist = [
                {"priority": 1, "step": "Capture cancellation notice and timestamp."},
                {"priority": 2, "step": "Request full refund or no-cost re-accommodation options."},
                {"priority": 3, "step": "Compare alternate departures within 24 hours."},
                {"priority": 4, "step": "Re-check hotel check-in policy for late arrival."},
            ]
        elif "missed connection" in lowered:
            scenario = "missed_connection"
            checklist = [
                {
                    "priority": 1,
                    "step": "Contact carrier support desk immediately for protection on next segment.",  # noqa: E501
                },
                {
                    "priority": 2,
                    "step": "Request interline transfer support and baggage transfer confirmation.",
                },
                {"priority": 3, "step": "Evaluate overnight stay compensation if available."},
                {"priority": 4, "step": "Re-sequence itinerary and local transport accordingly."},
            ]
        else:
            scenario = "delay"
            checklist = [
                {"priority": 1, "step": "Check updated departure gate/time and delay reason."},
                {"priority": 2, "step": "Reconfirm onward connection feasibility."},
                {"priority": 3, "step": "Trigger rebooking if connection risk crosses threshold."},
                {"priority": 4, "step": "Notify hotel/transport provider about revised ETA."},
            ]
        return {
            "intent": "disruption_support",
            "summary": f"Recovery checklist prepared for {scenario.replace('_', ' ')} scenario.",
            "recommendations": checklist,
            "confidence": 0.82,
            "assumptions": ["Operational policies and compensation vary by airline/hotel terms."],
            "follow_up_questions": [
                "Do you want to prioritize fastest recovery or lowest incremental cost?",
                "Should I draft a claim/refund checklist for documentation?",
            ],
            "applied_preferences": {},
        }

    def _answer_booking_assistance(self, *, query: str) -> dict[str, Any]:
        goal_id, plan_id = _extract_goal_plan_ids(query)
        action_steps = [
            {
                "step": 1,
                "action": "Generate and simulate plans first",
                "tools": ["travel_generate_plans", "travel_simulate", "travel_recommend"],
            },
            {
                "step": 2,
                "action": "Confirm selected goal_id and plan_id",
                "tools": ["travel_get_goal"],
            },
            {
                "step": 3,
                "action": "Execute booking with explicit confirmation",
                "tools": ["travel_book(confirm=true)"],
            },
        ]
        if goal_id and plan_id:
            action_steps.append(
                {
                    "step": 4,
                    "action": f"Ready to book {plan_id} for {goal_id}",
                    "tools": ["travel_book"],
                }
            )
        return {
            "intent": "booking_assistance",
            "summary": "Prepared a governed booking workflow with explicit confirmation gates.",
            "recommendations": action_steps,
            "confidence": 0.8 if goal_id and plan_id else 0.6,
            "assumptions": [
                "High-risk actions require explicit confirmation through Action Gateway before execution."  # noqa: E501
            ],
            "follow_up_questions": [
                "Should I proceed with booking once you confirm goal_id and plan_id?",
                "Do you want one final risk/price revalidation before booking?",
            ],
            "applied_preferences": {},
            "goal_id": goal_id,
            "plan_id": plan_id,
        }

    def _answer_trip_plan(
        self,
        *,
        origin: str,
        destination: str,
        check_in: str,
        check_out: str,
        budget: float,
        top_k: int,
        prefs: _UserPrefs,
        trip_spec: TravelTripSpec | None = None,
    ) -> dict[str, Any]:
        search_seat_class = prefs.seat_class
        if trip_spec is not None:
            seat_pref = trip_spec.preferences.get("seat_class")
            if isinstance(seat_pref, str) and seat_pref.strip():
                search_seat_class = seat_pref.strip()

        # Fetch flights and hotels concurrently (Claude Code pattern: parallel tool calls)
        from concurrent.futures import ThreadPoolExecutor as _TPE

        with _TPE(max_workers=2, thread_name_prefix="travel-tools") as _pool:
            _f_flights = _pool.submit(
                self._search_flights_mcp, origin, destination, check_in, search_seat_class
            )
            _f_hotels = _pool.submit(self._search_hotels_mcp, destination, check_in, check_out)
            try:
                flights = _f_flights.result(timeout=35)
            except Exception:
                flights = None
            try:
                hotels_mcp = _f_hotels.result(timeout=35)
            except Exception:
                hotels_mcp = None

        is_live_flights = True
        if not flights:
            flights = self.flight_search.search(
                origin, destination, check_in, seat_class=search_seat_class
            )
            is_live_flights = False

        is_live_hotels = bool(hotels_mcp)  # True only if MCP returned non-empty results
        hotels = (
            hotels_mcp
            if is_live_hotels
            else self.hotel_search.search(destination, check_in, check_out)
        )
        if not flights or not hotels:
            return {
                "intent": "trip_plan",
                "summary": "I could not generate candidates for this route/date combination.",
                "recommendations": [],
                "confidence": 0.2,
                "assumptions": [],
                "follow_up_questions": ["Try alternate dates or destination spellings."],
                "applied_preferences": prefs.to_dict(),
            }

        goal_preferences: dict[str, Any] = {
            "direct_flights_only": prefs.direct_flights_only,
            "refundable_only": prefs.refundable_only,
            "seat_class": prefs.seat_class,
            "min_hotel_stars": prefs.min_hotel_stars,
        }
        goal_constraints: dict[str, Any] = {}
        if trip_spec is not None:
            spec_prefs = trip_spec.preferences
            if spec_prefs.get("direct_flights_only"):
                goal_preferences["direct_flights_only"] = True
            if spec_prefs.get("refundable_only"):
                goal_preferences["refundable_only"] = True
            if "seat_class" in spec_prefs:
                goal_preferences["seat_class"] = str(spec_prefs["seat_class"])
            if "hotel_rating_min" in spec_prefs:
                try:
                    goal_preferences["min_hotel_stars"] = int(float(spec_prefs["hotel_rating_min"]))
                except (TypeError, ValueError):
                    pass
            if "no_early_morning_departure" in trip_spec.hard:
                goal_constraints["min_depart_hour"] = 8
            if "refundable_only" in trip_spec.hard:
                goal_preferences["refundable_only"] = True

        goal = TravelGoal(
            goal_id="preview",
            destination=destination,
            origin=origin,
            date_start=check_in,
            date_end=check_out,
            budget_amount=budget,
            preferences=goal_preferences,
            constraints=goal_constraints,
        )
        max_price = max((f.price + h.total_price) for f in flights for h in hotels)
        ranked: list[dict[str, Any]] = []
        for flight in flights:
            for hotel in hotels:
                if not self.constraint_checker.passes_all(flight, hotel, goal):
                    continue
                scores = self.scorer.score(flight, hotel, goal, max_price=max_price)
                ranked.append(
                    {
                        "flight": flight.to_dict(),
                        "hotel": hotel.to_dict(),
                        "total_cost": round(flight.price + hotel.total_price, 2),
                        "currency": "INR",
                        "score": scores["total"],
                        "score_breakdown": scores,
                        "rationale": (
                            f"{flight.airline} + {hotel.name} balances cost and comfort "
                            f"(score {scores['total']:.3f})."
                        ),
                    }
                )
        ranked.sort(key=lambda row: float(row["score"]), reverse=True)
        top = ranked[:top_k]
        return {
            "intent": "trip_plan",
            "summary": f"Top trip plan combinations for {origin} -> {destination}.",
            "recommendations": top,
            "confidence": 0.84 if top else 0.45,
            "assumptions": (
                ["TripSpec constraints and preferences are validated in scoring filters."]
                if (is_live_flights and is_live_hotels)
                else [
                    *([] if is_live_flights else ["Flight prices are model-generated previews."]),
                    *([] if is_live_hotels else ["Hotel availability is model-generated preview."]),
                    "TripSpec constraints and preferences are validated in scoring filters.",
                ]
            ),
            "follow_up_questions": [
                "Should I optimize more for lower cost or lower disruption risk?",
                "Do you want refundable-only options?",
            ],
            "applied_preferences": prefs.to_dict(),
        }
