"""Travel Concierge Service — orchestrates memory, planning, validation, and replanning.

Public API
----------
plan(query, user_id, session_id)   → dict with trip_pack + full cognitive response
replan(disruption_text, session_id) → ReplanResult
get_trip_pack(session_id)          → TripPack | None
get_session(session_id)            → ConciergeSession | None
list_sessions(user_id)             → list[dict]

Usage
-----
    from brain.travel.assistant import TravelPocketAssistant
    from brain.travel.concierge.service import TravelConciergeService
    from brain.travel.concierge.session_store import ConciergeSessionStore

    assistant = TravelPocketAssistant(db_path)
    store = ConciergeSessionStore(db_path)
    svc = TravelConciergeService(assistant, store)

    response = svc.plan(
        "Plan a long weekend trip from Delhi to Dharamshala for 2 adults. "
        "Vegetarian-friendly, low hassle travel, arrive by 10pm.",
        user_id="alice",
    )
    print(response["trip_pack"]["shareable_text"])

    result = svc.replan("Hotel is unavailable — rebook without breaking the plan.", response["session_id"])
    print(result.to_dict())
"""  # noqa: E501

from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any

from brain.providers.setup_hints import resolve_gemini_api_key

from .memory_agent import ConciergeMemoryAgent
from .policy_checker import TripPolicyChecker
from .replanner import TripReplanner, parse_disruption
from .schemas import ConciergePreferences, ConciergeSession, ReplanResult, TripPack
from .session_store import ConciergeSessionStore
from .trip_pack import TripPackBuilder

logger = logging.getLogger(__name__)

_GROUNDER_UNSET = object()  # sentinel distinguishing "not provided" from explicit None


# Lazy import — grounding is an optional capability
def _get_grounder() -> "Any | None":
    """Return a GeminiMapsGrounder configured from env, or None if unavailable."""
    try:
        from brain.config import get_settings
        from brain.travel.grounding import GeminiMapsGrounder, GroundingCache

        settings = get_settings()
        cfg = settings.maps_grounding

        # Build cache path next to main DB
        cache_path = settings.paths.state_dir / "maps_grounding_cache.db"
        cache = GroundingCache(
            db_path=cache_path,
            default_ttl_seconds=cfg.cache_ttl_seconds,
        )
        # Merge env override into model/timeout
        api_key = resolve_gemini_api_key()
        model = os.environ.get("SB_TRAVEL_MAPS_GROUNDING_MODEL", cfg.model)
        timeout_s = int(
            os.environ.get("SB_TRAVEL_MAPS_GROUNDING_TIMEOUT_SECONDS", str(cfg.timeout_seconds))
        )
        max_retries = int(
            os.environ.get("SB_TRAVEL_MAPS_GROUNDING_MAX_RETRIES", str(cfg.max_retries))
        )
        enable_widget = os.environ.get(
            "SB_TRAVEL_MAPS_GROUNDING_ENABLE_WIDGET", str(cfg.enable_widget)
        ).lower() in ("1", "true", "yes")

        return GeminiMapsGrounder(
            api_key=api_key,
            model=model,
            timeout_s=timeout_s,
            enable_widget_default=enable_widget,
            max_retries=max_retries,
            cache=cache,
        )
    except Exception as exc:
        logger.debug("concierge: grounding unavailable: %s", exc)
        return None


class TravelConciergeService:
    """High-level concierge that wraps ``TravelPocketAssistant`` with:

    * preference memory (recall across sessions, persist after planning)
    * policy validation (timing, dietary, budget)
    * trip pack generation (one-page shareable artifact)
    * replanning on disruption (hotel unavailable, flight delayed …)
    """

    def __init__(
        self,
        assistant: Any,  # TravelPocketAssistant — imported lazily to avoid circular
        session_store: ConciergeSessionStore,
        memory_store: Any | None = None,
        memory_agent: ConciergeMemoryAgent | None = None,
        policy_checker: TripPolicyChecker | None = None,
        pack_builder: TripPackBuilder | None = None,
        replanner: TripReplanner | None = None,
        grounder: Any = _GROUNDER_UNSET,  # GeminiMapsGrounder | None | _GROUNDER_UNSET
    ) -> None:
        self._assistant = assistant
        self._store = session_store
        self._memory_store = memory_store
        self._event_log = getattr(assistant, "_event_log", None)
        self._memory = memory_agent or ConciergeMemoryAgent(event_log=self._event_log)
        self._policy = policy_checker or TripPolicyChecker()
        self._pack = pack_builder or TripPackBuilder(event_log=self._event_log)
        self._replanner = replanner or TripReplanner(
            self._policy,
            self._pack,
            event_log=self._event_log,
        )
        # _GROUNDER_UNSET = lazy-init on first geo query
        # None           = explicitly disabled (no grounding)
        # instance       = use this grounder
        self._grounder = None if grounder is _GROUNDER_UNSET else grounder
        self._grounder_resolved = grounder is not _GROUNDER_UNSET

    # ── Plan ─────────────────────────────────────────────────────────────────

    def plan(
        self,
        query: str,
        user_id: str = "default",
        session_id: str | None = None,
        *,
        include_diagnostics: bool = False,
    ) -> dict[str, Any]:
        """Build a trip plan and generate a Trip Pack.

        Steps
        -----
        1. Recall stored preferences from memory (if available).
        2. Extract new preferences from the query.
        3. Merge and apply preferences to the cognitive loop.
        4. Run ``answer_cognitive()`` on the assistant.
        5. Validate the plan (policy checker).
        6. Generate Trip Pack.
        7. Persist session + preferences.

        Returns the cognitive-loop response dict augmented with:
          - ``session_id``
          - ``trip_pack`` (TripPack.to_dict())
          - ``preferences`` (ConciergePreferences.to_dict())
          - ``policy_violations`` (list[PolicyViolation.to_dict()])
        """
        sid = session_id or uuid.uuid4().hex[:16]

        # 1–2. Preferences: recall + extract
        recalled = self._memory.recall_from_memory(user_id, self._memory_store)
        extracted = self._memory.extract_from_query(query)
        prefs = recalled.merge(extracted)

        # 3. Enrich query with explicit preferences before sending to cognitive loop
        enriched_query = _enrich_query(query, prefs)
        logger.debug("concierge.plan: enriched_query=%r", enriched_query[:200])

        # 4. Run cognitive planning loop
        try:
            response: dict[str, Any] = self._assistant.answer_cognitive(
                enriched_query, user_id=user_id
            )
        except Exception as exc:
            logger.error("concierge.plan: assistant error: %s", exc)
            response = {
                "intent": "trip_plan",
                "summary": f"Planning error: {exc}",
                "recommendations": [],
                "confidence": 0.0,
            }

        # Extract trip components for downstream steps
        flights = _pick_flights(response)
        hotels = _pick_hotels(response)
        origin, destination, date_start, date_end, budget = _extract_trip_slots(
            response, enriched_query
        )

        # 5. Policy validation
        violations = self._policy.validate(flights, hotels, prefs, budget, destination)

        # 6. Trip pack
        trip_pack: TripPack | None = None
        if flights or hotels:
            try:
                trip_pack = self._pack.build(
                    flights=flights,
                    hotels=hotels,
                    preferences=prefs,
                    origin=origin,
                    destination=destination,
                    date_start=date_start,
                    date_end=date_end,
                    budget=budget,
                )
            except Exception as exc:
                logger.warning("concierge.plan: trip pack build error: %s", exc)

        # 7. Persist session
        now = datetime.now(timezone.utc).isoformat()
        plan_snapshot = dict(response)
        plan_snapshot.update(
            {
                "plan_id": sid,
                "origin": origin,
                "destination": destination,
                "date_start": date_start,
                "date_end": date_end,
                "budget": budget,
            }
        )
        session = ConciergeSession(
            session_id=sid,
            user_id=user_id,
            preferences=prefs,
            active_plan=plan_snapshot,
            trip_pack=trip_pack,
            created_at=now,
            updated_at=now,
        )
        self._store.save(session)

        # Persist preferences for next session
        self._memory.persist_preferences(user_id, prefs, self._memory_store)

        # 7b. Optional Maps Grounding for location-specific enrichment
        grounding_result: dict[str, Any] | None = None
        grounding_result = self._try_maps_grounding(enriched_query, destination)

        # Build augmented response
        result = dict(response)
        result["session_id"] = sid
        result["preferences"] = prefs.to_dict()
        result["policy_violations"] = [v.to_dict() for v in violations]
        result["trip_pack"] = trip_pack.to_dict() if trip_pack else None
        if grounding_result is not None:
            result["maps_grounding"] = grounding_result
        if not include_diagnostics:
            result.pop("_turn_report", None)
        return result

    # ── Replan ───────────────────────────────────────────────────────────────

    def replan(
        self,
        disruption_text: str,
        session_id: str,
    ) -> ReplanResult:
        """Replan a trip after a disruption.

        Steps
        -----
        1. Load session.
        2. Parse disruption (natural language → DisruptionEvent).
        3. Run the minimal search/fix via TripReplanner.
        4. Persist updated session.

        Returns a ``ReplanResult`` with what changed and an updated TripPack.
        """
        session = self._store.load(session_id)
        if session is None:
            logger.warning("concierge.replan: session %r not found", session_id)
            result = ReplanResult(original_plan_id="unknown")
            result.changes.append(f"Session '{session_id}' not found — cannot replan")
            result.confidence = 0.0
            return result

        disruption = parse_disruption(disruption_text, event_log=self._event_log)
        logger.info(
            "concierge.replan: session=%s type=%s component=%s",
            session_id,
            disruption.event_type,
            disruption.affected_component,
        )

        result = self._replanner.replan(
            session=session,
            disruption=disruption,
            search_flights_fn=self._search_flights,
            search_hotels_fn=self._search_hotels,
        )

        # Update session with disruption + replan history
        now = datetime.now(timezone.utc).isoformat()
        session.disruption_history.append(disruption)
        session.replan_history.append(result)
        if result.trip_pack is not None:
            object.__setattr__(session, "trip_pack", result.trip_pack)
        object.__setattr__(session, "updated_at", now)
        self._store.save(session)

        return result

    # ── Accessors ─────────────────────────────────────────────────────────────

    def get_trip_pack(self, session_id: str) -> TripPack | None:
        session = self._store.load(session_id)
        return session.trip_pack if session else None

    def get_session(self, session_id: str) -> ConciergeSession | None:
        return self._store.load(session_id)

    def list_sessions(self, user_id: str = "") -> list[dict[str, Any]]:
        return self._store.list_sessions(user_id)

    # ── Maps Grounding ────────────────────────────────────────────────────────

    def _resolve_grounder(self) -> "Any | None":
        """Lazily resolve the grounder on first call."""
        if not self._grounder_resolved:
            self._grounder = _get_grounder()
            self._grounder_resolved = True
        return self._grounder

    def _try_maps_grounding(
        self,
        query: str,
        destination: str,
        *,
        grounding_override: bool | None = None,
    ) -> "dict[str, Any] | None":
        """Attempt Maps Grounding for geo-intent queries.

        Returns a serialisable dict with text, citations, etc. or None when
        grounding is not needed / not available.
        """
        from brain.travel.grounding.policy import needs_maps_grounding

        if not needs_maps_grounding(query, override=grounding_override):
            return None

        grounder = self._resolve_grounder()
        if grounder is None:
            return None

        try:
            from brain.travel.grounding import MapsGroundingRequest

            # Build query enriched with destination context for better grounding
            ground_query = query
            if destination and destination.lower() not in query.lower():
                ground_query = f"{query} in {destination}"

            gr = grounder.ground(MapsGroundingRequest(query=ground_query))
            result = gr.to_dict()
            return result
        except Exception as exc:
            logger.debug("concierge: grounding call error: %s", exc)
            return None

    # ── Internal search wrappers ──────────────────────────────────────────────

    def _search_flights(
        self, origin: str, dest: str, date: str, seat_class: str = "economy"
    ) -> list[Any]:
        try:
            return self._assistant._search_flights_mcp(origin, dest, date, seat_class) or []
        except Exception as exc:
            logger.debug("concierge: flight search error: %s", exc)
            return []

    def _search_hotels(self, destination: str, check_in: str, check_out: str) -> list[Any]:
        try:
            return self._assistant._search_hotels_mcp(destination, check_in, check_out) or []
        except Exception as exc:
            logger.debug("concierge: hotel search error: %s", exc)
            return []


# ── Helpers ───────────────────────────────────────────────────────────────────


def _enrich_query(query: str, prefs: "ConciergePreferences") -> str:
    """Append preference signals to the query so the cognitive loop honours them."""
    extras: list[str] = []
    if prefs.dietary != "any":
        extras.append(f"{prefs.dietary}-friendly food options required")
    if prefs.low_hassle:
        extras.append("prefer low-hassle travel with direct flights where possible")
    if prefs.arrive_by:
        extras.append(f"must arrive by {prefs.arrive_by}")
    if prefs.hotel_style not in ("comfort", "any"):
        extras.append(f"{prefs.hotel_style} hotel style preferred")
    if prefs.min_hotel_stars > 3:
        extras.append(f"minimum {prefs.min_hotel_stars}-star hotel")
    if extras:
        return query.rstrip(".") + ". " + "; ".join(extras) + "."
    return query


def _pick_flights(response: dict[str, Any]) -> list[Any]:
    recs = response.get("recommendations") or []
    for rec in recs:
        if isinstance(rec, dict):
            f = rec.get("flight")
            if f is not None:
                return [f]
    return []


def _pick_hotels(response: dict[str, Any]) -> list[Any]:
    recs = response.get("recommendations") or []
    for rec in recs:
        if isinstance(rec, dict):
            h = rec.get("hotel")
            if h is not None:
                return [h]
    return []


def _extract_trip_slots(response: dict[str, Any], query: str) -> tuple[str, str, str, str, float]:
    """Pull origin/destination/dates/budget from the cognitive response."""
    ts = response.get("trip_spec") or {}
    origin = ts.get("origin") or response.get("origin") or ""
    destination = ts.get("destination") or response.get("destination") or ""
    dates = ts.get("dates") or {}
    date_start = dates.get("depart") or response.get("date_start") or ""
    date_end = dates.get("return_date") or response.get("date_end") or ""
    budget_info = ts.get("budget") or {}
    budget = float(budget_info.get("total") or response.get("budget") or 0)
    return origin, destination, date_start, date_end, budget
