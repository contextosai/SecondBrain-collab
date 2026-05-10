"""Trip Replanner — re-optimizes a trip when reality changes.

Disruption types handled
------------------------
hotel_unavailable   Search for alternative hotel; preserve flights + itinerary.
flight_delayed      Adjust timing notes, check layover/connection windows.
flight_cancelled    Search for alternative flight; rebuild trip pack.
price_spike         Re-search both flights and hotels within budget.
weather             Flag the risk; suggest flexible alternatives.
sold_out            Alias for hotel_unavailable / flight_cancelled depending on component.

The replanner parses natural-language disruption descriptions into a
``DisruptionEvent`` using LLM classification where available, falling back
to regex patterns, then runs the minimal search required to fix the plan,
leaving unaffected components unchanged.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

from brain.eval.prompt_runtime import generate_with_prompt
from brain.prompts import PromptStore

from .schemas import (
    ConciergeSession,
    DisruptionEvent,
    PolicyViolation,
    ReplanResult,
)
from .policy_checker import TripPolicyChecker
from .trip_pack import TripPackBuilder

logger = logging.getLogger(__name__)
_PROMPT_STORE = PromptStore(allow_overrides=False)

# ── LLM helpers ───────────────────────────────────────────────────────────────

_llm: Any = None
_llm_init_failed: bool = False


def _get_llm() -> Any:
    global _llm, _llm_init_failed
    if _llm_init_failed:
        return None
    if _llm is None:
        try:
            from brain.config import get_settings
            from brain.providers import make_provider

            settings = get_settings()
            provider_name = (
                settings.resilience.providers[0] if settings.resilience.providers else "openai"
            )
            _llm = make_provider(provider_name, model=None)
        except Exception:
            _llm_init_failed = True
            return None
    return _llm


def _parse_llm_json(text: str) -> dict:
    raw = text.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("\n", 1)[0]
    if raw.startswith("json"):
        raw = raw[4:].strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(raw[start : end + 1])
            except json.JSONDecodeError:
                pass
    return {}


def _parse_with_llm(
    description: str,
    *,
    llm: Any | None = None,
    event_log: Any | None = None,
) -> DisruptionEvent | None:
    """Try to parse a disruption via LLM; return None on any failure."""
    llm = _get_llm() if llm is None else llm
    if llm is None:
        return None
    try:
        runtime = generate_with_prompt(
            llm,
            prompt_store=_PROMPT_STORE,
            prompt_id="travel.concierge.disruption",
            variables={"description": description},
            tools=[],
            request_text=description,
            callsite="travel.concierge.disruption",
            event_log=event_log,
        )
        data = _parse_llm_json(runtime.result.text or "")
        if not data:
            return None

        valid_event_types = {
            "hotel_unavailable",
            "flight_cancelled",
            "flight_delayed",
            "price_spike",
            "weather",
            "unknown",
        }
        valid_components = {
            "hotel",
            "outbound_flight",
            "return_flight",
            "activity",
            "route",
        }
        valid_severities = {"low", "medium", "high", "critical"}

        event_type = data.get("event_type", "unknown")
        if event_type not in valid_event_types:
            event_type = "unknown"
        affected_component = data.get("affected_component", "")
        if affected_component not in valid_components:
            affected_component = ""
        severity = data.get("severity", "medium")
        if severity not in valid_severities:
            severity = "medium"

        metadata: dict[str, Any] = {}
        delay_raw = data.get("delay_minutes")
        if isinstance(delay_raw, (int, float)) and delay_raw:
            metadata["delay_minutes"] = int(delay_raw)

        return DisruptionEvent(
            event_id=uuid.uuid4().hex[:8],
            event_type=event_type,
            affected_component=affected_component,
            description=description,  # always preserve original
            severity=severity,
            detected_at=datetime.now(timezone.utc).isoformat(),
            metadata=metadata,
        )
    except Exception as exc:
        logger.debug("concierge.replanner: LLM disruption parse failed: %s", exc)
        return None


# ── Natural-language disruption parser ───────────────────────────────────────

_DISRUPTION_PATTERNS: list[tuple[re.Pattern[str], str, str]] = [
    # (pattern, event_type, affected_component)
    (
        re.compile(r"hotel.{0,40}(?:unavailable|sold.?out|not available|full|booked)", re.I),
        "hotel_unavailable",
        "hotel",
    ),
    (
        re.compile(r"flight.{0,40}(?:cancel|cancelled|cancelled)", re.I),
        "flight_cancelled",
        "outbound_flight",
    ),
    (re.compile(r"flight.{0,40}(?:delay|delayed)", re.I), "flight_delayed", "outbound_flight"),
    (re.compile(r"price.{0,40}(?:spike|hike|jump|increas|gone up)", re.I), "price_spike", "hotel"),
    (re.compile(r"(?:weather|storm|flood|landslide)", re.I), "weather", "route"),
    (re.compile(r"(?:sold.?out|unavailable)", re.I), "hotel_unavailable", "hotel"),
    (re.compile(r"(?:delayed|delay)", re.I), "flight_delayed", "outbound_flight"),
    (re.compile(r"cancel", re.I), "flight_cancelled", "outbound_flight"),
]

_SEVERITY_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"critical|emergency|stuck|stranded", re.I), "critical"),
    (re.compile(r"major|severe|serious|bad", re.I), "high"),
    (re.compile(r"minor|slight|small|little", re.I), "low"),
]

_DELAY_MINUTES_PATTERN = re.compile(
    r"(\d+)\s*(?:hour|hr|h)s?\s*(?:delay|delayed)?|"
    r"delayed?\s+by\s+(\d+)\s*(?:hour|hr|h)",
    re.I,
)


def parse_disruption(
    description: str,
    *,
    llm: Any | None = None,
    event_log: Any | None = None,
) -> DisruptionEvent:
    """Parse a natural-language disruption into a DisruptionEvent.

    Tries LLM classification first; falls back to regex patterns on failure.

    Examples
    --------
    >>> parse_disruption("hotel is unavailable")
    DisruptionEvent(event_type='hotel_unavailable', ...)

    >>> parse_disruption("flight delayed by 3 hours")
    DisruptionEvent(event_type='flight_delayed', metadata={'delay_minutes': 180}, ...)
    """
    llm_event = _parse_with_llm(description, llm=llm, event_log=event_log)
    if llm_event is not None:
        return llm_event

    event_type = "unknown"
    affected_component = ""
    for pattern, etype, comp in _DISRUPTION_PATTERNS:
        if pattern.search(description):
            event_type = etype
            affected_component = comp
            break

    severity = "medium"
    for pattern, sev in _SEVERITY_PATTERNS:
        if pattern.search(description):
            severity = sev
            break

    metadata: dict[str, Any] = {}
    delay_m = _DELAY_MINUTES_PATTERN.search(description)
    if delay_m:
        hours = int(delay_m.group(1) or delay_m.group(2) or 0)
        metadata["delay_minutes"] = hours * 60

    return DisruptionEvent(
        event_id=uuid.uuid4().hex[:8],
        event_type=event_type,
        affected_component=affected_component,
        description=description,
        severity=severity,
        detected_at=datetime.now(timezone.utc).isoformat(),
        metadata=metadata,
    )


# ── Replanner ─────────────────────────────────────────────────────────────────


class TripReplanner:
    """Re-optimises a trip plan when disruptions occur.

    Args
    ----
    policy_checker: Used to validate the new plan after replanning.
    pack_builder:   Used to regenerate the TripPack artifact.
    """

    def __init__(
        self,
        policy_checker: TripPolicyChecker | None = None,
        pack_builder: TripPackBuilder | None = None,
        event_log: Any | None = None,
    ) -> None:
        self._policy = policy_checker or TripPolicyChecker()
        self._pack_builder = pack_builder or TripPackBuilder(event_log=event_log)
        self._event_log = event_log

    def replan(
        self,
        session: ConciergeSession,
        disruption: DisruptionEvent,
        search_flights_fn: Callable[..., list[Any] | None],
        search_hotels_fn: Callable[..., list[Any] | None],
    ) -> ReplanResult:
        """Run the minimal re-search to fix the disrupted plan.

        Returns a ``ReplanResult`` describing what changed and an updated
        ``TripPack`` if replanning succeeded.
        """
        result = ReplanResult(
            original_plan_id=session.active_plan.get("plan_id", "unknown"),
            disruption=disruption,
        )

        handler = {
            "hotel_unavailable": self._replan_hotel,
            "sold_out": self._replan_hotel,
            "flight_cancelled": self._replan_flight,
            "flight_delayed": self._replan_flight_delay,
            "price_spike": self._replan_price_spike,
            "weather": self._replan_weather,
        }.get(disruption.event_type, self._replan_unknown)

        handler(session, disruption, search_flights_fn, search_hotels_fn, result)
        return result

    # ── Handlers ──────────────────────────────────────────────────────────────

    def _replan_hotel(
        self,
        session: ConciergeSession,
        disruption: DisruptionEvent,
        _search_flights: Callable[..., list[Any] | None],
        search_hotels: Callable[..., list[Any] | None],
        result: ReplanResult,
    ) -> None:
        """Hotel unavailable → find alternative, preserve flights."""
        plan = session.active_plan
        dest = session.destination or plan.get("destination", "")
        check_in = session.date_start or plan.get("date_start", "")
        check_out = session.date_end or plan.get("date_end", "")
        budget = session.budget

        # Current hotel to exclude
        current_hotel = _extract_hotel(plan)
        current_name = _obj_attr(current_hotel, "name", "")

        # Search alternatives
        alternatives = search_hotels(dest, check_in, check_out) or []
        alternatives = [h for h in alternatives if _obj_attr(h, "name", "") != current_name]

        if alternatives:
            new_hotel = alternatives[0]
            old_price = _obj_attr(current_hotel, "total_price", 0.0)
            new_price = _obj_attr(new_hotel, "total_price", 0.0)
            result.cost_delta = float(new_price) - float(old_price)
            result.confidence = 0.85
            result.changes.append(
                f"Hotel: {current_name or 'previous hotel'} → {_obj_attr(new_hotel, 'name', '?')}"
            )
            result.changes.append(f"Cost delta: ₹{result.cost_delta:+,.0f}")
            result.preserved.append("Outbound flight booking preserved")
            result.preserved.append("Return flight booking preserved")
            result.preserved.append("Day-by-day itinerary and activities preserved")

            # Build updated trip pack
            flights = _extract_flights(plan)
            prefs = session.preferences
            violations = self._policy.validate(flights, alternatives, prefs, budget, dest)
            result.policy_violations = violations

            result.trip_pack = self._pack_builder.build(
                flights=flights,
                hotels=alternatives,
                preferences=prefs,
                origin=session.origin or plan.get("origin", ""),
                destination=dest,
                date_start=check_in,
                date_end=check_out,
                budget=budget,
            )
        else:
            result.confidence = 0.2
            result.fallback_used = True
            result.changes.append("No alternative hotels found in current price range")
            result.changes.append("Suggestion: extend budget or change dates")

    def _replan_flight(
        self,
        session: ConciergeSession,
        disruption: DisruptionEvent,
        search_flights: Callable[..., list[Any] | None],
        search_hotels: Callable[..., list[Any] | None],
        result: ReplanResult,
    ) -> None:
        """Flight cancelled → find alternative flight, preserve hotel."""
        plan = session.active_plan
        orig = session.origin or plan.get("origin", "")
        dest = session.destination or plan.get("destination", "")
        date_start = session.date_start or plan.get("date_start", "")
        date_end = session.date_end or plan.get("date_end", "")
        budget = session.budget
        prefs = session.preferences

        seat_class = (
            prefs.preferred_transport if prefs.preferred_transport == "flight" else "economy"
        )
        new_flights = search_flights(orig, dest, date_start, seat_class) or []

        # Exclude the cancelled flight
        cancelled_id = _obj_attr(
            _extract_flights(plan)[0] if _extract_flights(plan) else {}, "flight_id", ""
        )
        alternatives = [f for f in new_flights if _obj_attr(f, "flight_id", "") != cancelled_id]

        if alternatives:
            old_flight = _extract_flights(plan)
            old_price = _obj_attr(old_flight[0], "price", 0.0) if old_flight else 0.0
            new_price = _obj_attr(alternatives[0], "price", 0.0)
            result.cost_delta = float(new_price) - float(old_price)
            result.confidence = 0.80
            result.changes.append(
                f"Flight rebooked: {_obj_attr(alternatives[0], 'airline', '?')} "
                f"{orig} → {dest} on {date_start}"
            )
            result.changes.append(f"Cost delta: ₹{result.cost_delta:+,.0f}")
            result.preserved.append("Hotel booking preserved")
            result.preserved.append("Itinerary preserved — only transport changed")

            hotels = _extract_hotels(plan)
            violations = self._policy.validate(alternatives, hotels, prefs, budget, dest)
            result.policy_violations = violations

            result.trip_pack = self._pack_builder.build(
                flights=alternatives,
                hotels=hotels,
                preferences=prefs,
                origin=orig,
                destination=dest,
                date_start=date_start,
                date_end=date_end,
                budget=budget,
            )
        else:
            result.confidence = 0.15
            result.fallback_used = True
            result.changes.append("No alternative flights found on this route")
            result.changes.append("Suggestion: try alternative dates or nearby airports")

    def _replan_flight_delay(
        self,
        session: ConciergeSession,
        disruption: DisruptionEvent,
        _search_flights: Callable[..., list[Any] | None],
        _search_hotels: Callable[..., list[Any] | None],
        result: ReplanResult,
    ) -> None:
        """Flight delayed → update timing notes; no re-search needed."""
        delay_mins = int(disruption.metadata.get("delay_minutes", 0))
        delay_label = (
            f"{delay_mins // 60}h {delay_mins % 60}m" if delay_mins else "unknown duration"
        )

        result.confidence = 0.90
        result.changes.append(f"Flight delayed by {delay_label}")
        result.changes.append("Check-in timing notes updated in Trip Pack")

        if delay_mins > 0:
            plan = session.active_plan
            flights = _extract_flights(plan)
            hotels = _extract_hotels(plan)
            prefs = session.preferences
            dest = session.destination or plan.get("destination", "")

            violations = self._policy.validate(flights, hotels, prefs, session.budget, dest)
            # Add delay-specific violation
            violations.append(
                PolicyViolation(
                    rule="flight_delay",
                    description=f"Outbound flight delayed by {delay_label}",
                    severity="warning" if delay_mins < 180 else "high",
                    suggestion=(
                        "Contact hotel to update expected check-in time. "
                        "If delay > 3h, airline may owe meals/accommodation — ask at desk."
                    ),
                )
            )
            result.policy_violations = violations
            result.preserved.append("Hotel booking preserved")
            result.preserved.append("Itinerary preserved; Day 1 timing adjusted")

            # Rebuild trip pack with updated notes
            result.trip_pack = self._pack_builder.build(
                flights=flights,
                hotels=hotels,
                preferences=prefs,
                origin=session.origin or plan.get("origin", ""),
                destination=dest,
                date_start=session.date_start or plan.get("date_start", ""),
                date_end=session.date_end or plan.get("date_end", ""),
                budget=session.budget,
            )

    def _replan_price_spike(
        self,
        session: ConciergeSession,
        disruption: DisruptionEvent,
        search_flights: Callable[..., list[Any] | None],
        search_hotels: Callable[..., list[Any] | None],
        result: ReplanResult,
    ) -> None:
        """Price spike → re-search both to find best-value alternative."""
        plan = session.active_plan
        orig = session.origin or plan.get("origin", "")
        dest = session.destination or plan.get("destination", "")
        date_start = session.date_start or plan.get("date_start", "")
        date_end = session.date_end or plan.get("date_end", "")
        budget = session.budget
        prefs = session.preferences

        new_flights = search_flights(orig, dest, date_start, "economy") or []
        new_hotels = search_hotels(dest, date_start, date_end) or []

        if new_flights and new_hotels:
            old_flights = _extract_flights(plan)
            old_hotels = _extract_hotels(plan)
            old_total = (
                (
                    _obj_attr(old_flights[0], "price", 0.0)
                    + _obj_attr(old_hotels[0], "total_price", 0.0)
                )
                if old_flights and old_hotels
                else 0.0
            )
            new_total = _obj_attr(new_flights[0], "price", 0.0) + _obj_attr(
                new_hotels[0], "total_price", 0.0
            )
            result.cost_delta = float(new_total) - float(old_total)
            result.confidence = 0.75
            result.changes.append("Best-value flight + hotel combination updated")
            result.changes.append(f"New total estimate: ₹{new_total:,.0f}")
            if result.cost_delta > 0:
                result.changes.append(
                    f"Price increased by ₹{result.cost_delta:,.0f} — consider flexible dates"
                )

            violations = self._policy.validate(new_flights, new_hotels, prefs, budget, dest)
            result.policy_violations = violations
            result.trip_pack = self._pack_builder.build(
                flights=new_flights,
                hotels=new_hotels,
                preferences=prefs,
                origin=orig,
                destination=dest,
                date_start=date_start,
                date_end=date_end,
                budget=budget,
            )
        else:
            result.confidence = 0.2
            result.fallback_used = True
            result.changes.append("Could not find alternatives within current budget")

    def _replan_weather(
        self,
        session: ConciergeSession,
        disruption: DisruptionEvent,
        _sf: Callable[..., list[Any] | None],
        _sh: Callable[..., list[Any] | None],
        result: ReplanResult,
    ) -> None:
        """Weather disruption → advisory + flexible options suggested."""
        result.confidence = 0.60
        result.changes.append(f"Weather disruption detected: {disruption.description}")
        result.changes.append("Advisory: monitor airline/hotel cancellation policies")
        result.preserved.append("Current bookings preserved pending weather update")
        result.policy_violations = [
            PolicyViolation(
                rule="weather_advisory",
                description=disruption.description,
                severity="high" if disruption.severity in ("high", "critical") else "warning",
                suggestion=(
                    "Check airline's weather waiver policy — many waive change fees. "
                    "Hotel cancellation: contact property directly for force-majeure terms."
                ),
            )
        ]

    def _replan_unknown(
        self,
        session: ConciergeSession,
        disruption: DisruptionEvent,
        _sf: Callable[..., list[Any] | None],
        _sh: Callable[..., list[Any] | None],
        result: ReplanResult,
    ) -> None:
        result.confidence = 0.3
        result.changes.append(
            f"Unrecognised disruption type '{disruption.event_type}': {disruption.description}"
        )
        result.changes.append("No automatic replanning performed — review plan manually.")


# ── Plan extraction helpers ───────────────────────────────────────────────────


def _extract_flights(plan: dict[str, Any]) -> list[Any]:
    """Pull flight objects from a cognitive-loop plan dict."""
    recs = plan.get("recommendations") or []
    for rec in recs:
        if isinstance(rec, dict):
            f = rec.get("flight")
            if f is not None:
                return [f]
    # Flat structure fallback
    f = plan.get("flight")
    if f is not None:
        return [f]
    return []


def _extract_hotels(plan: dict[str, Any]) -> list[Any]:
    recs = plan.get("recommendations") or []
    for rec in recs:
        if isinstance(rec, dict):
            h = rec.get("hotel")
            if h is not None:
                return [h]
    h = plan.get("hotel")
    if h is not None:
        return [h]
    return []


def _extract_hotel(plan: dict[str, Any]) -> Any:
    hotels = _extract_hotels(plan)
    return hotels[0] if hotels else {}


def _obj_attr(obj: Any, key: str, default: Any = "") -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)
