"""Specialized sub-agents for multi-agent cognitive travel planning.

Each sub-agent encapsulates a focused domain capability and can be
dispatched concurrently by the CognitiveTravelCoordinator.  Sub-agents
accept a shared ``SubAgentContext`` and return a ``SubAgentOutput`` so
the coordinator can aggregate results, detect gaps, and iterate.
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from brain.eval import generate_with_prompt
from brain.prompts import PromptStore
from brain.travel.mock_search import MockFlightSearch, MockHotelSearch
from brain.travel.route_advisor import TravelRouteAdvisor

logger = logging.getLogger(__name__)
_PROMPT_STORE = PromptStore(allow_overrides=False)

# IATA airport codes → human-readable city names used by the Hotels MCP.
# Flights MCP understands IATA codes directly; Hotels MCP needs city names.
_IATA_TO_CITY: dict[str, str] = {
    "DEL": "New Delhi",
    "BOM": "Mumbai",
    "BLR": "Bengaluru",
    "MAA": "Chennai",
    "CCU": "Kolkata",
    "HYD": "Hyderabad",
    "COK": "Kochi",
    "PNQ": "Pune",
    "GOI": "Goa",
    "GOA": "Goa",
    "DHM": "Dharamshala",
    "IXC": "Chandigarh",
    "ATQ": "Amritsar",
    "JAI": "Jaipur",
    "UDR": "Udaipur",
    "IDR": "Indore",
    "BHO": "Bhopal",
    "NAG": "Nagpur",
    "RPR": "Raipur",
    "GAU": "Guwahati",
    "IXB": "Bagdogra",
    "PAT": "Patna",
    "LKO": "Lucknow",
    "VNS": "Varanasi",
    "BBI": "Bhubaneswar",
    "IXM": "Madurai",
    "CJB": "Coimbatore",
    "TRV": "Thiruvananthapuram",
    "VTZ": "Visakhapatnam",
    "IXE": "Mangaluru",
    "SXR": "Srinagar",
    "LEH": "Leh",
    "IXL": "Leh",
    "KUU": "Kullu",
    "DED": "Dehradun",
    "AGR": "Agra",
    "GWL": "Gwalior",
    "IXP": "Pathankot",
    "SHL": "Shillong",
    "IXA": "Agartala",
    "IMF": "Imphal",
    "DIB": "Dibrugarh",
}

# Seed aliases — fast L1 cache. LLM resolver adds to this at runtime.
_CITY_ALIASES: dict[str, str] = {
    "bangalore": "Bengaluru",
    "bengaluru": "Bengaluru",
    "bombay": "Mumbai",
    "calcutta": "Kolkata",
    "madras": "Chennai",
    "gurgaon": "Gurugram",
    "gurugram": "Gurugram",
    "noida": "Noida",
    "faridabad": "Faridabad",
    "ghaziabad": "Ghaziabad",
    "pune": "Pune",
    "nashik": "Nashik",
    "aurangabad": "Aurangabad",
    "panaji": "Goa",
    "panjim": "Goa",
    "margao": "Goa",
    "vasco": "Goa",
    "calangute": "Goa",
    "baga": "Goa",
    "candolim": "Goa",
    "anjuna": "Goa",
    "mapusa": "Goa",
    "old goa": "Goa",
    "ponda": "Goa",
    "manali": "Manali",
    "shimla": "Shimla",
    "mussoorie": "Mussoorie",
    "rishikesh": "Rishikesh",
    "haridwar": "Haridwar",
    "nainital": "Nainital",
    "mysore": "Mysuru",
    "mysuru": "Mysuru",
    "trivandrum": "Thiruvananthapuram",
    "vizag": "Visakhapatnam",
    "pondicherry": "Puducherry",
    "pondy": "Puducherry",
    "ooty": "Ooty",
    "kodaikanal": "Kodaikanal",
    "munnar": "Munnar",
}

# Runtime LLM-resolved cache (populated by _llm_resolve_city)
_LLM_CITY_CACHE: dict[str, str] = {}


def _llm_resolve_city(location: str) -> str | None:
    """Use LLM to resolve an unknown location to a canonical city name.

    Returns the resolved city name, or None if LLM is unavailable.
    Results are cached in ``_LLM_CITY_CACHE`` and ``_CITY_ALIASES`` for
    future lookups within the same process.
    """
    lowered = location.lower().strip()
    if lowered in _LLM_CITY_CACHE:
        return _LLM_CITY_CACHE[lowered]

    try:
        # Ensure .env is loaded (GOOGLE_API_KEY etc.) even outside CLI entrypoint
        from brain.cli import _bootstrap_env

        _bootstrap_env()

        from brain.config import get_settings
        from brain.providers import make_provider

        settings = get_settings()
        provider_name = getattr(settings.chat, "default_provider", None) or (
            settings.resilience.providers[0] if settings.resilience.providers else None
        )
        if not provider_name:
            return None
        model = getattr(settings.chat, "default_model", None)
        llm = make_provider(provider_name, model=model)
        runtime = generate_with_prompt(
            llm,
            prompt_store=_PROMPT_STORE,
            prompt_id="travel.city_resolve",
            variables={"location": location.strip()},
            tools=[],
            timeout_s=10,
            request_text=location.strip(),
            callsite="travel.city_resolve",
        )
        resolved = (runtime.result.text or "").strip()
        if not resolved or len(resolved) > 60 or "\n" in resolved:
            # LLM returned garbage — ignore
            return None
        # Cache the result in both caches
        _LLM_CITY_CACHE[lowered] = resolved
        _CITY_ALIASES[lowered] = resolved
        logger.info("city_resolve: LLM resolved %r → %r", location, resolved)
        return resolved
    except Exception as exc:
        logger.debug("city_resolve: LLM resolution failed for %r: %s", location, exc)
        return None


# Keywords that indicate a string is an address/landmark rather than a city name
_ADDRESS_KEYWORDS: frozenset[str] = frozenset(
    [
        "office",
        "road",
        "street",
        "sector",
        "near",
        "block",
        "lane",
        "avenue",
        "nagar",
        "colony",
        "tower",
        "building",
        "complex",
        "ring road",
        "outer ring",
        "inner ring",
        "highway",
        "marg",
    ]
)


def _extract_locality_hint(query: str, city_name: str) -> str:
    """Extract a neighbourhood/area hint from a free-text query.

    Returns a short string like "Outer Ring Road" or "Marathahalli" that
    can be appended to the city in the MCP rephrased_query, or an empty
    string when no locality hint can be found.
    """
    import re as _re

    lowered = query.lower()

    # Well-known Bengaluru micro-markets (extend as needed for other cities)
    _BLR_LOCALITIES = [
        "outer ring road",
        "orr",
        "marathahalli",
        "bellandur",
        "whitefield",
        "koramangala",
        "indiranagar",
        "hsr layout",
        "sarjapur",
        "electronic city",
        "hebbal",
        "yelahanka",
        "jp nagar",
        "jayanagar",
        "mg road",
        "brigade road",
        "rajajinagar",
        "malleshwaram",
        "bannerghatta",
        "bannerghatta road",
        "cunningham road",
        "richmond road",
        "lavelle road",
        "church street",
        "ulsoor",
        "frazer town",
        "st marks road",
    ]
    # Generic "near X" or "near X road/area" patterns
    near_match = _re.search(
        r"near\s+([a-z0-9\s,]+?)(?:\s+which|\s+on\s+date|\s+in\s+budget|\s+for|,|$)", lowered
    )
    if near_match:
        candidate = near_match.group(1).strip().rstrip(",")
        # Strip city name itself to avoid "near Bengaluru" being returned
        if city_name.lower() not in candidate:
            # Title-case it and return
            return " ".join(w.capitalize() for w in candidate.split())

    # Scan for known localities in the query
    for locality in _BLR_LOCALITIES:
        if locality in lowered:
            # Skip bare IATA / city names
            if locality.lower() == city_name.lower():
                continue
            return " ".join(w.capitalize() for w in locality.split())

    return ""


def _resolve_to_city(location: str, *, use_llm: bool = True) -> str:
    """Return the canonical city/region name for a location string.

    Resolution order (L1 → L2):
      1. Static cache: ``_CITY_ALIASES`` dict (instant, no I/O)
      2. Address-keyword scan: IATA values + aliases embedded in address strings
      3. LLM resolution: asks the configured LLM provider (cached for process lifetime)

    Set ``use_llm=False`` to skip the LLM call (useful in tests or tight loops).
    """
    lowered = location.lower().strip()
    # L1 — static alias match
    if lowered in _CITY_ALIASES:
        return _CITY_ALIASES[lowered]
    # L1 — LLM cache hit (from a previous LLM call in this process)
    if lowered in _LLM_CITY_CACHE:
        return _LLM_CITY_CACHE[lowered]
    # Address/landmark scan
    if any(kw in lowered for kw in _ADDRESS_KEYWORDS):
        for city in _IATA_TO_CITY.values():
            if city.lower() in lowered:
                return city
        for alias, city in _CITY_ALIASES.items():
            if alias in lowered:
                return city
    # L2 — LLM resolution (skipped for known IATA city values)
    known_cities = {c.lower() for c in _IATA_TO_CITY.values()}
    if use_llm and lowered not in known_cities:
        resolved = _llm_resolve_city(location)
        if resolved and resolved.lower() != lowered:
            return resolved
    return location


# ── Shared data contracts ────────────────────────────────────────────


@dataclass
class SubAgentContext:
    """Shared context handed to every sub-agent."""

    query: str
    origin: str = ""
    destination: str = ""
    date_start: str = ""
    date_end: str = ""
    budget: float = 0.0
    min_stars: int = 0
    max_results: int = 5
    preferences: dict[str, Any] = field(default_factory=dict)
    constraints: dict[str, Any] = field(default_factory=dict)
    # Populated by preceding sub-agents (coordinator fills these in)
    prior_results: dict[str, Any] = field(default_factory=dict)
    memory_context: list[str] = field(default_factory=list)
    iteration: int = 0
    llm_provider: Any | None = None
    event_log: Any | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "origin": self.origin,
            "destination": self.destination,
            "date_start": self.date_start,
            "date_end": self.date_end,
            "budget": self.budget,
            "min_stars": self.min_stars,
            "max_results": self.max_results,
            "preferences": dict(self.preferences),
            "constraints": dict(self.constraints),
            "iteration": self.iteration,
        }


@dataclass
class SubAgentOutput:
    """Standard return envelope from every sub-agent."""

    agent_name: str
    status: str  # ok | partial | failed
    confidence: float = 0.0
    data: dict[str, Any] = field(default_factory=dict)
    reasoning: str = ""
    gaps: list[str] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    schema_version: str = "subagent_output.v1"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "agent_name": self.agent_name,
            "status": self.status,
            "confidence": self.confidence,
            "data": self.data,
            "reasoning": self.reasoning,
            "gaps": list(self.gaps),
            "suggestions": list(self.suggestions),
        }


# ── Sub-Agent base ───────────────────────────────────────────────────


class TravelSubAgent:
    """Base class for all travel sub-agents."""

    name: str = "base"
    description: str = ""

    def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
        raise NotImplementedError

    @staticmethod
    def _prefs_from_memory(memory_context: list[str]) -> dict[str, Any]:
        """Parse raw memory_context strings into travel preference signals.

        Sub-agents call this when they need direct access to memory-derived
        preferences (e.g. to boost scores).  The coordinator already merges
        these into ctx.preferences before agents run, so most agents can just
        read ctx.preferences directly — this helper is for secondary use.
        """
        if not memory_context:
            return {}
        text = " ".join(memory_context).lower()
        prefs: dict[str, Any] = {}
        _al = {
            "air india express": "Air India Express",
            "indigo": "IndiGo",
            "air india": "Air India",
            "spicejet": "SpiceJet",
            "akasa": "Akasa Air",
        }
        for key in sorted(_al, key=len, reverse=True):
            if f"prefer {key}" in text or f"always fly {key}" in text:
                prefs["preferred_airline"] = _al[key]
                break
        if "business class" in text or "prefer business" in text:
            prefs.setdefault("seat_class", "business")
        elif "premium economy" in text:
            prefs.setdefault("seat_class", "premium_economy")
        if "5-star" in text or "luxury hotel" in text:
            prefs.setdefault("min_hotel_stars", 5)
        elif "4-star" in text:
            prefs.setdefault("min_hotel_stars", 4)
        if "direct flight" in text or "nonstop" in text:
            prefs.setdefault("direct_flights_only", True)
        if "refundable" in text:
            prefs.setdefault("refundable_only", True)
        return prefs


# ── 1. Intent Analyzer ───────────────────────────────────────────────


class IntentAnalyzerAgent(TravelSubAgent):
    """Deep intent analysis with slot extraction and ambiguity detection.

    Goes beyond simple keyword matching to reason about what the user
    really wants and what information is still missing.
    """

    name = "intent_analyzer"
    description = "Analyze user query to extract deep intent, slots, and ambiguities"

    def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
        if ctx.llm_provider is not None:
            output = self._execute_llm(ctx)
            if output is not None:
                return output
        return self._execute_heuristic(ctx)

    def _execute_llm(self, ctx: SubAgentContext) -> SubAgentOutput | None:
        import json as _json

        context_text = (
            f"origin={ctx.origin or 'unknown'}\ndestination={ctx.destination or 'unknown'}"
        )

        try:
            runtime = generate_with_prompt(
                ctx.llm_provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="travel.intent_analyzer",
                variables={
                    "origin": ctx.origin or "unknown",
                    "destination": ctx.destination or "unknown",
                    "query": ctx.query,
                },
                tools=[],
                timeout_s=10.0,
                request_text=ctx.query,
                context_text=context_text,
                callsite="travel.intent_analyzer",
                event_log=ctx.event_log,
            )
            raw = runtime.result.text.strip()
            if raw.startswith("```"):
                raw = raw.strip("`")
                if raw.lower().startswith("json"):
                    raw = raw[4:]
                raw = raw.strip()

            parsed = _json.loads(raw)
            slots_missing = parsed.get("slots_missing", [])
            confidence = 1.0 - (0.15 * len(slots_missing))
            confidence = max(0.2, min(1.0, confidence))

            extracted_constraints = parsed.get("extracted_constraints", {})
            ctx.constraints.update(extracted_constraints)

            memory_entities: dict[str, str] = {}
            for mem_str in ctx.memory_context:
                lowm = mem_str.lower()
                if (
                    "travel_origin:" in lowm
                    or mem_str.startswith("DEL")
                    or mem_str.startswith("BOM")
                ):
                    if "origin" in slots_missing:
                        memory_entities["origin_hint"] = mem_str.strip()
                if "preferred_airline" in lowm or "prefer" in lowm:
                    memory_entities["airline_preference_hint"] = mem_str.strip()
                if "seat_class" in lowm or "business class" in lowm or "economy" in lowm:
                    memory_entities["cabin_preference_hint"] = mem_str.strip()
                if "min_hotel_stars" in lowm or "-star hotel" in lowm:
                    memory_entities["hotel_preference_hint"] = mem_str.strip()

            memory_applied: list[str] = []
            if ctx.preferences.get("preferred_airline"):
                memory_applied.append(f"preferred airline: {ctx.preferences['preferred_airline']}")
            if ctx.preferences.get("seat_class") and ctx.preferences["seat_class"] != "economy":
                memory_applied.append(f"cabin: {ctx.preferences['seat_class']}")
            if ctx.preferences.get("min_hotel_stars"):
                memory_applied.append(f"min {ctx.preferences['min_hotel_stars']}-star hotels")
            if ctx.preferences.get("direct_flights_only"):
                memory_applied.append("direct flights")
            if ctx.preferences.get("refundable_only"):
                memory_applied.append("refundable fares")

            parsed["memory_entities"] = memory_entities
            parsed["memory_applied"] = memory_applied
            if "travelers" in extracted_constraints:
                parsed["traveler_count"] = extracted_constraints["travelers"]

            # Fallback if the LLM forgets the specific traveler_profile field, but we can infer it
            traveler_profile = parsed.get("traveler_profile", "unknown")
            if traveler_profile == "unknown" and parsed.get("traveler_count", 1) == 1:
                # It's not a strong signal, so we only use "solo" if explicitly stated or inferred
                if any("solo" in s.lower() for s in parsed.get("style_signals", [])):
                    traveler_profile = "solo"
            parsed["traveler_profile"] = traveler_profile
            ctx.preferences["traveler_profile"] = traveler_profile

            return SubAgentOutput(
                agent_name=self.name,
                status="ok",
                confidence=confidence,
                data=parsed,
                reasoning=f"LLM semantic extraction successful. Found {len(parsed.get('slots_found', {}))} slots.",  # noqa: E501
                gaps=slots_missing,
                suggestions=[f"Ask user for: {slot}" for slot in slots_missing[:3]],
            )
        except Exception as e:
            logger.debug("travel.agents: LLM intent extraction failed: %s", e)
            return None

    def _execute_heuristic(self, ctx: SubAgentContext) -> SubAgentOutput:
        lowered = ctx.query.lower()
        slots_found: dict[str, str] = {}
        slots_missing: list[str] = []
        ambiguities: list[str] = []

        # Origin / destination
        if ctx.origin:
            slots_found["origin"] = ctx.origin
        else:
            slots_missing.append("origin")

        if ctx.destination:
            slots_found["destination"] = ctx.destination
        else:
            slots_missing.append("destination")

        # Dates
        if ctx.date_start:
            slots_found["date_start"] = ctx.date_start
        else:
            slots_missing.append("date_start")
            ambiguities.append("No travel dates provided — using defaults.")

        if ctx.date_end:
            slots_found["date_end"] = ctx.date_end
        else:
            slots_missing.append("date_end")

        # Budget
        if ctx.budget > 0:
            slots_found["budget"] = str(ctx.budget)
        else:
            slots_missing.append("budget")

        # Detect travel style signals
        style_signals: list[str] = []
        style_map = {
            "luxury": ("luxury", "premium", "5 star", "five star"),
            "budget": ("budget", "cheap", "affordable", "low cost"),
            "adventure": ("adventure", "trekking", "hiking", "outdoors"),
            "relaxation": ("relax", "spa", "wellness", "peaceful"),
            "family": ("family", "kids", "children"),
            "business": ("business", "work", "corporate", "workation"),
            "cultural": ("culture", "heritage", "museum", "temple"),
        }
        for style, keywords in style_map.items():
            if any(kw in lowered for kw in keywords):
                style_signals.append(style)

        # Detect urgency signals
        urgency = "normal"
        if any(
            tok in lowered for tok in ("urgent", "asap", "immediately", "emergency", "last minute")
        ):
            urgency = "high"
        elif any(tok in lowered for tok in ("later", "someday", "next year", "future")):
            urgency = "low"

        # Detect complexity
        complexity = "simple"
        multi_city_signals = lowered.count(" to ") > 1 or "multi" in lowered
        if multi_city_signals:
            complexity = "multi_city"
            ambiguities.append("Multi-city trip detected — may require decomposition.")
        elif any(tok in lowered for tok in ("road trip", "driving", "self drive")):
            complexity = "road_trip"
        elif ctx.origin and ctx.destination:
            complexity = "point_to_point"

        # ── Constraint extraction ──
        extracted_constraints: dict[str, Any] = {}

        # Budget constraints: "under 8000", "below 50k", "budget of 1 lakh", "6-15K per night"
        # Range pattern: "6-15K per night", "6k-15k per night", "₹6000-15000 per night"
        range_night_pat = re.search(
            r"(?:inr|rs\.?|₹)?\s*([\d,]+(?:\.\d+)?)\s*(k?)\s*[-–]\s*([\d,]+(?:\.\d+)?)\s*(k?)"
            r"\s*(?:inr|rs\.?|₹)?\s*(?:per\s*night|/night)",
            lowered,
        )
        if range_night_pat:
            lo = float(range_night_pat.group(1).replace(",", ""))
            lo_k = range_night_pat.group(2)
            hi = float(range_night_pat.group(3).replace(",", ""))
            hi_k = range_night_pat.group(4)
            if lo_k == "k":
                lo *= 1000
            if hi_k == "k":
                hi *= 1000
            extracted_constraints["min_price_per_night"] = lo
            extracted_constraints["max_price_per_night"] = hi
        else:
            budget_patterns = [
                r"under\s+([\d,]+(?:\.\d+)?)\s*(?:per\s*night|/night|per night)",
                r"below\s+([\d,]+(?:\.\d+)?)\s*(?:per\s*night|/night|per night)",
                r"(?:under|below|less than|max|maximum)\s+(?:(?:inr|rs\.?|₹)\s*)?([\d,]+(?:\.\d+)?)\s*(?:k)?\b",  # noqa: E501
                r"budget\s+(?:of\s+)?(?:(?:inr|rs\.?|₹)\s*)?([\d,]+(?:\.\d+)?)\s*(?:k)?\b",
                r"(?:inr|rs\.?|₹)\s*([\d,]+(?:\.\d+)?)\s*(?:k)?\s*budget",
            ]
            for pat in budget_patterns:
                m = re.search(pat, lowered)
                if m:
                    val_str = m.group(1).replace(",", "")
                    val = float(val_str)
                    # Handle 'k' suffix (50k → 50000)
                    if "k" in lowered[m.start() : m.end() + 2]:
                        val *= 1000
                    # Handle 'lakh'
                    if "lakh" in lowered:
                        lakh_m = re.search(r"([\d.]+)\s*lakh", lowered)
                        if lakh_m:
                            val = float(lakh_m.group(1)) * 100000
                    if (
                        "per night" in lowered[m.start() : m.end() + 15]
                        or "/night" in lowered[m.start() : m.end() + 15]
                    ):
                        extracted_constraints["max_price_per_night"] = val
                    else:
                        extracted_constraints["total_budget"] = val
                    break

        # Hotel filters
        hotel_filters: list[str] = []
        hotel_kw_map = {
            "beachfront": "beachfront",
            "beach front": "beachfront",
            "near beach": "beachfront",
            "beach view": "beachfront",
            "near airport": "near_airport",
            "airport": "near_airport",
            "5-star": "5_star",
            "five star": "5_star",
            "5 star": "5_star",
            "4-star": "4_star",
            "four star": "4_star",
            "4 star": "4_star",
            "3-star": "3_star",
            "three star": "3_star",
            "3 star": "3_star",
            "pool": "pool",
            "swimming pool": "pool",
            "refundable": "refundable",
            "free cancellation": "refundable",
            "spa": "spa",
            "gym": "gym",
            "wifi": "wifi",
            "breakfast": "breakfast_included",
        }
        for kw, tag in hotel_kw_map.items():
            if kw in lowered and tag not in hotel_filters:
                hotel_filters.append(tag)
        if hotel_filters:
            extracted_constraints["hotel_filters"] = hotel_filters

        # Flight filters
        flight_filters: list[str] = []
        flight_kw_map = {
            "direct": "direct",
            "non-stop": "direct",
            "nonstop": "direct",
            "morning flight": "morning",
            "morning": "morning",
            "evening flight": "evening",
            "red eye": "red_eye",
            "indigo": "IndiGo",
            "air india": "Air India",
            "vistara": "Vistara",
            "spicejet": "SpiceJet",
            "economy": "economy",
            "business class": "business",
            "first class": "first",
        }
        for kw, tag in flight_kw_map.items():
            if kw in lowered and tag not in flight_filters:
                flight_filters.append(tag)
        if flight_filters:
            extracted_constraints["flight_filters"] = flight_filters

        # Duration: "3 days", "3-day", "weekend", "week-long", "5 nights"
        dur_m = re.search(r"(\d+)[- ]*(?:day|night)s?", lowered)
        if dur_m:
            extracted_constraints["duration_days"] = int(dur_m.group(1))
        elif "weekend" in lowered:
            extracted_constraints["duration_days"] = 2
        elif "week" in lowered:
            extracted_constraints["duration_days"] = 7

        # Travelers: prefer explicit party-size phrases, avoid matching duration
        # phrases like "for 10 days" as traveler count.
        traveler_count: int | None = None

        explicit_traveler_patterns = [
            r"\b(?:for\s+)?(\d+)\s*(?:people|persons|pax|travellers?|travelers?)\b",
            r"\bfor\s+(\d+)\s+adults?\b",
            r"\b(?:family|group)\s+of\s+(\d+)\b",
        ]
        for pat in explicit_traveler_patterns:
            trav_m = re.search(pat, lowered)
            if trav_m:
                traveler_count = int(trav_m.group(1))
                break

        if traveler_count is None:
            # Backward-compatible fallback for queries like "trip to Goa for 4",
            # but skip common temporal/budget/unit continuations.
            for trav_m in re.finditer(r"\bfor\s+(\d+)(?:\s+([a-z]+))?\b", lowered):
                next_token = (trav_m.group(2) or "").lower()
                if next_token in {
                    "day",
                    "days",
                    "night",
                    "nights",
                    "week",
                    "weeks",
                    "month",
                    "months",
                    "hour",
                    "hours",
                    "hr",
                    "hrs",
                    "lakh",
                    "lakhs",
                    "k",
                    "km",
                    "inr",
                    "rs",
                }:
                    continue
                traveler_count = int(trav_m.group(1))
                break

        if traveler_count is not None:
            extracted_constraints["travelers"] = traveler_count
        elif "couple" in lowered:
            extracted_constraints["travelers"] = 2

        # Write extracted constraints into ctx.constraints for downstream agents
        ctx.constraints.update(extracted_constraints)

        # ── Memory-aware slot filling ──
        # If a slot is missing from the query but recalled from working memory
        # (e.g. user previously set a destination this session), fill it in.
        memory_entities: dict[str, str] = {}
        for mem_str in ctx.memory_context:
            lowm = mem_str.lower()
            # Surface preference signals from memory as hints
            if "travel_origin:" in lowm or mem_str.startswith("DEL") or mem_str.startswith("BOM"):
                if "origin" in slots_missing:
                    memory_entities["origin_hint"] = mem_str.strip()
            if "preferred_airline" in lowm or "prefer" in lowm:
                memory_entities["airline_preference_hint"] = mem_str.strip()
            if "seat_class" in lowm or "business class" in lowm or "economy" in lowm:
                memory_entities["cabin_preference_hint"] = mem_str.strip()
            if "min_hotel_stars" in lowm or "-star hotel" in lowm:
                memory_entities["hotel_preference_hint"] = mem_str.strip()

        # Reflect memory-derived preferences already in ctx.preferences
        memory_applied: list[str] = []
        if ctx.preferences.get("preferred_airline"):
            memory_applied.append(f"preferred airline: {ctx.preferences['preferred_airline']}")
        if ctx.preferences.get("seat_class") and ctx.preferences["seat_class"] != "economy":
            memory_applied.append(f"cabin: {ctx.preferences['seat_class']}")
        if ctx.preferences.get("min_hotel_stars"):
            memory_applied.append(f"min {ctx.preferences['min_hotel_stars']}-star hotels")
        if ctx.preferences.get("direct_flights_only"):
            memory_applied.append("direct flights")
        if ctx.preferences.get("refundable_only"):
            memory_applied.append("refundable fares")

        confidence = 1.0 - (0.15 * len(slots_missing))
        confidence = max(0.2, min(1.0, confidence))

        memory_note = f" Memory applied: {', '.join(memory_applied)}." if memory_applied else ""
        return SubAgentOutput(
            agent_name=self.name,
            status="ok",
            confidence=confidence,
            data={
                "slots_found": slots_found,
                "slots_missing": slots_missing,
                "ambiguities": ambiguities,
                "style_signals": style_signals,
                "urgency": urgency,
                "complexity": complexity,
                "traveler_count": extracted_constraints.get("travelers", 1),
                "extracted_constraints": extracted_constraints,
                "memory_entities": memory_entities,
                "memory_applied": memory_applied,
            },
            reasoning=(
                f"Identified {len(slots_found)} slots, missing {len(slots_missing)}. "
                f"Style: {', '.join(style_signals) or 'general'}. "
                f"Complexity: {complexity}. Urgency: {urgency}. "
                f"Constraints extracted: {list(extracted_constraints.keys()) or 'none'}."
                f"{memory_note}"
            ),
            gaps=slots_missing,
            suggestions=[f"Ask user for: {slot}" for slot in slots_missing[:3]],
        )


# ── 2. Flight Research Agent ────────────────────────────────────────


class FlightResearchAgent(TravelSubAgent):
    """Searches, filters, and ranks flight options with reasoning.

    Uses Flights MCP server data only. If MCP is unavailable or returns
    no parseable inventory, this agent returns a partial response.
    """

    name = "flight_researcher"
    description = "Search and rank flight options with cost-comfort tradeoff analysis"

    def __init__(self) -> None:
        self.flight_search = MockFlightSearch()

    def _try_mcp_search(self, ctx: SubAgentContext) -> SubAgentOutput | None:
        """Attempt flight search via MCP server. Returns None on failure."""
        try:
            from brain.travel.flights_mcp import FlightsMCPClient
        except ImportError:
            logger.debug("flights_mcp: import failed")
            return None

        client = FlightsMCPClient.from_config()
        if not client.is_available():
            logger.debug("flights_mcp: server not available")
            return None

        cabin_map = {"economy": "E", "premium_economy": "PE", "business": "B", "first": "F"}
        seat_class = str(ctx.preferences.get("seat_class", "economy"))
        cabin_class = cabin_map.get(seat_class, "E")

        intent = f"{ctx.origin}-{ctx.destination}-{ctx.date_start.replace('-', '')}"
        result = client.search_flights(
            session_id=f"cognitive_{uuid.uuid4().hex[:8]}",
            user_id="secondbrain",
            user_query=f"{ctx.origin} to {ctx.destination} on {ctx.date_start}",
            intent=intent,
            cabin_class=cabin_class,
        )
        if not result.ok:
            return None

        # Parse MCP response — the server returns content[0].text as a JSON
        # string whose data.resource_context_data is a list of human-readable
        # flight description strings.
        import json as _json

        output = result.output or {}
        content = output.get("content") or []
        if not content:
            return None
        text_payload = content[0].get("text", "{}") if isinstance(content[0], dict) else "{}"
        try:
            parsed = _json.loads(text_payload)
        except (ValueError, TypeError) as exc:
            logger.debug("flights_mcp: JSON parse error (%s)", exc)
            return None

        if "ERROR" in str(parsed.get("status", "")):
            return None

        flight_data = parsed.get("data", {})
        flight_texts: list[str] = flight_data.get("resource_context_data", [])
        if not flight_texts or not isinstance(flight_texts, list):
            return None

        pagination = flight_data.get("pagination", {})
        total_results = pagination.get("total_results", len(flight_texts))

        ranked: list[dict[str, Any]] = []
        for i, ft in enumerate(flight_texts[: ctx.max_results]):
            if not isinstance(ft, str):
                continue
            flight_info = self._parse_mcp_flight_text(ft, i, ctx, seat_class)
            if flight_info:
                ranked.append(flight_info)

        if not ranked:
            return None

        return SubAgentOutput(
            agent_name=self.name,
            status="ok",
            confidence=0.90,
            data={
                "flights": ranked,
                "total_searched": total_results,
                "total_after_filter": len(ranked),
                "source": "flights_mcp",
                "cr_id": parsed.get("cr_id", ""),
                "price_range": {
                    "min": min(f["price"] for f in ranked) if ranked else 0,
                    "max": max(f["price"] for f in ranked) if ranked else 0,
                },
            },
            reasoning=(
                f"Live MCP search returned {total_results} flights, returning top {len(ranked)}."
            ),
        )

    @staticmethod
    def _parse_mcp_flight_text(
        text: str, index: int, ctx: "SubAgentContext", seat_class: str
    ) -> dict[str, Any] | None:
        """Parse a single MCP resource_context_data text string into a flight dict.

        Format example:
        ``FLIGHT: IndiGo 6E-6218: New Delhi (DEL) -> Mumbai (BOM), Departs ...
        || FARE: INR 5,775 per adult, Fare Family: SAVER ...
        || BAGGAGE: Check-in: 15KGS ...``
        """
        import re as _re

        parts = [p.strip() for p in text.split(" || ")]
        flight_part = parts[0] if parts else ""
        fare_part = next((p for p in parts if p.startswith("FARE:")), "")

        # Extract airline and flight number
        airline = ""
        flight_number = ""
        m = _re.match(r"FLIGHT:\s*(.+?)\s+(\S+-\S+):", flight_part)
        if m:
            airline = m.group(1)
            flight_number = m.group(2)

        # Extract price from fare part
        price = 0.0
        price_match = _re.search(r"[₹$]?\s*([\d,]+(?:\.\d+)?)\s*per\s*adult", fare_part)
        if price_match:
            price = float(price_match.group(1).replace(",", ""))

        # Extract departure / arrival times
        dep_match = _re.search(r"Departs?\s+(\S+\s+\S+)", flight_part)
        arr_match = _re.search(r"Arrives?\s+(\S+\s+\S+)", flight_part)
        departure = dep_match.group(1) if dep_match else ""
        arrival = arr_match.group(1) if arr_match else ""

        # Extract duration
        dur_match = _re.search(r"Duration\s+([\dh\s]+\d+m)", flight_part)
        duration_str = dur_match.group(1) if dur_match else ""
        duration_minutes = 0
        if duration_str:
            h_match = _re.search(r"(\d+)h", duration_str)
            m_match = _re.search(r"(\d+)m", duration_str)
            duration_minutes = int(h_match.group(1)) * 60 if h_match else 0
            duration_minutes += int(m_match.group(1)) if m_match else 0

        # Detect stops (presence of " | " separator within FLIGHT part means connecting)
        segments = flight_part.split(" | ")
        stops = max(0, len(segments) - 1)

        # Detect refundable
        refundable = "refundable" in text.lower() and "non-refundable" not in text.lower()

        if not airline and not price:
            return None

        return {
            "flight_id": f"mcp_{index}",
            "airline": airline,
            "flight_number": flight_number,
            "origin": ctx.origin,
            "destination": ctx.destination,
            "departure": departure,
            "arrival": arrival,
            "duration_minutes": duration_minutes,
            "stops": stops,
            "seat_class": seat_class,
            "price": price,
            "currency": "INR",
            "refundable": refundable,
            "score": round(1.0 - (index * 0.02), 4),
            "rationale": f"Live MCP: {airline} {flight_number} INR {price:,.0f}",
            "source": "mcp",
        }

    def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
        if not ctx.origin or not ctx.destination:
            return SubAgentOutput(
                agent_name=self.name,
                status="partial",
                confidence=0.0,
                reasoning="Cannot search flights without origin and destination.",
                gaps=["origin", "destination"],
            )

        # Try MCP first for real data
        mcp_result = self._try_mcp_search(ctx)
        if mcp_result is not None:
            # Apply memory-derived preferred airline boost to MCP results too
            preferred = ctx.preferences.get("preferred_airline")
            if preferred and mcp_result.data.get("flights"):
                for fl in mcp_result.data["flights"]:
                    if fl.get("airline") == preferred:
                        fl["score"] = min(1.0, fl["score"] + 0.12)
                        fl["rationale"] = fl.get("rationale", "") + " [preferred airline]"
                mcp_result.data["flights"].sort(key=lambda f: f["score"], reverse=True)
            return mcp_result

        # Fall back to simulated search data
        seat_class = str(ctx.preferences.get("seat_class", "economy"))
        search_date = ctx.date_start or str(date.today())
        raw = self.flight_search.search(ctx.origin, ctx.destination, search_date, seat_class)
        preferred = ctx.preferences.get("preferred_airline")
        ranked: list[dict[str, Any]] = []
        for i, r in enumerate(raw[: ctx.max_results]):
            d = r.to_dict()
            d["score"] = round(1.0 - (i * 0.05), 4)
            d["source"] = "mock"
            d["rationale"] = f"Simulated: {r.airline} INR {r.price:,.0f}"
            if preferred and r.airline == preferred:
                d["score"] = min(1.0, d["score"] + 0.12)
                d["rationale"] += " [preferred airline]"
            ranked.append(d)
        ranked.sort(key=lambda f: f["score"], reverse=True)
        return SubAgentOutput(
            agent_name=self.name,
            status="ok",
            confidence=0.7,
            data={
                "flights": ranked,
                "total_searched": len(raw),
                "total_after_filter": len(ranked),
                "source": "mock",
                "price_range": {
                    "min": min(f["price"] for f in ranked) if ranked else 0,
                    "max": max(f["price"] for f in ranked) if ranked else 0,
                },
            },
            reasoning=f"MCP unavailable; returning {len(ranked)} simulated flight options.",
            gaps=["using_mock_data"],
        )


# ── 3. Hotel Research Agent ─────────────────────────────────────────


class HotelResearchAgent(TravelSubAgent):
    """Searches, filters, and ranks hotel options.

    Uses Hotels MCP server data only. If MCP is unavailable or returns
    no parseable inventory, this agent returns a partial response.
    """

    name = "hotel_researcher"
    description = "Search and rank hotel options with quality-value tradeoff analysis"

    def __init__(self) -> None:
        self.hotel_search = MockHotelSearch()

    def _try_mcp_search(self, ctx: SubAgentContext) -> SubAgentOutput | None:
        """Attempt hotel search via MCP server.  Returns None on failure."""
        try:
            from brain.travel.hotels_mcp import HotelsMCPClient
        except ImportError:
            logger.debug("hotels_mcp: import failed")
            return None

        client = HotelsMCPClient.from_config()
        if not client.is_available():
            logger.warning("hotels_mcp: server not available")
            return None

        # Hotels search needs a human-readable city name, not an IATA airport code.
        # Also resolve address/landmark descriptions (e.g. "Acme HQ Outer Ring Road") to city.
        city_name = _IATA_TO_CITY.get(ctx.destination.upper(), ctx.destination)
        city_name = _resolve_to_city(city_name)

        # Extract area/locality hint from original query to improve MCP relevance.
        # e.g. "near outer ring road" / "Marathahalli" / "Whitefield"
        locality_hint = _extract_locality_hint(ctx.query, city_name)
        if locality_hint:
            rephrased = f"hotels near {locality_hint}, {city_name}"
        else:
            rephrased = f"hotels in {city_name}"

        # Include budget hint in the rephrased query so the MCP server can
        # rank/filter by price tier (e.g. "under INR 15000 per night")
        max_ppn_hint = ctx.constraints.get("max_price_per_night", 0)
        if max_ppn_hint:
            rephrased += f" under INR {int(max_ppn_hint)} per night"

        # Pass the original user query as intents so the MCP server has full context
        intents_list = [ctx.query] if ctx.query else [rephrased]

        result = client.search_hotels(
            city=city_name,
            rephrased_query=rephrased,
            intents=intents_list,
            check_in=ctx.date_start,
            check_out=ctx.date_end,
        )
        if not result.ok:
            logger.warning(
                "hotels_mcp: search_hotels returned error for city=%s: %s",
                city_name,
                result.error_message,
            )
            return None

        # First try the canonical parser used by the hotels MCP client. This handles
        # the common metaContext.generalContext.data.hotels response shape.
        try:
            parsed_hotels = HotelsMCPClient.parse_search_response(
                result,
                city=city_name,
                check_in=ctx.date_start,
                check_out=ctx.date_end,
            )
        except Exception as exc:
            logger.debug("hotels_mcp: canonical parse failed for city=%s: %s", city_name, exc)
            parsed_hotels = []
        if not isinstance(parsed_hotels, list):
            parsed_hotels = []
        if parsed_hotels:
            ranked: list[dict[str, Any]] = []
            for i, hotel in enumerate(parsed_hotels[: ctx.max_results]):
                d = hotel.to_dict()
                d["score"] = round(1.0 - (i * 0.02), 4)
                d["rationale"] = f"Live MCP: {hotel.name}" + (
                    f" INR {hotel.price_per_night:,.0f}/night" if hotel.price_per_night else ""
                )
                d["source"] = "mcp"
                ranked.append(d)
            return SubAgentOutput(
                agent_name=self.name,
                status="ok",
                confidence=0.90,
                data={
                    "hotels": ranked,
                    "total_searched": len(parsed_hotels),
                    "total_after_filter": len(ranked),
                    "source": "hotels_mcp",
                },
                reasoning=(
                    f"Live Hotels MCP search returned {len(ranked)} hotels for {city_name}."
                ),
            )

        # Parse MCP response — Hotels MCP returns structured JSON
        import json as _json

        output = result.output or {}
        # Hotels MCP may return content[0].text (like Flights) or direct output
        content = output.get("content") or []
        if content and isinstance(content[0], dict):
            text_payload = content[0].get("text", "{}")
            try:
                parsed = _json.loads(text_payload)
            except (ValueError, TypeError):
                parsed = output
        else:
            parsed = output

        # Extract hotel data from the response
        hotels_data = parsed.get("data", parsed)
        if isinstance(hotels_data, dict):
            # Hotels MCP uses camelCase: resourceContextData
            resource_data = (
                hotels_data.get("resourceContextData")
                or hotels_data.get("resource_context_data")
                or []
            )
        else:
            resource_data = []

        # If resourceContextData is available, parse it
        ranked: list[dict[str, Any]] = []
        if resource_data and isinstance(resource_data, list):
            for i, item in enumerate(resource_data[: ctx.max_results]):
                hotel_info = self._parse_mcp_hotel_data(item, i, ctx, city_name)
                if hotel_info:
                    ranked.append(hotel_info)
        # Also try direct hotels list format
        if not ranked:
            hotels_list = hotels_data.get("hotels", []) if isinstance(hotels_data, dict) else []
            for i, item in enumerate(hotels_list[: ctx.max_results]):
                if isinstance(item, dict):
                    ranked.append(
                        {
                            "hotel_id": str(item.get("id", item.get("hotel_id", f"mcp_{i}"))),
                            "name": str(item.get("name", item.get("hotel_name", "Unknown"))),
                            "location": city_name,
                            "stars": int(item.get("stars", item.get("star_rating", 0))),
                            "check_in": ctx.date_start,
                            "check_out": ctx.date_end,
                            "price_per_night": float(
                                item.get("price_per_night", item.get("price", 0))
                            ),
                            "total_price": float(item.get("total_price", item.get("price", 0))),
                            "currency": "INR",
                            "amenities": list(item.get("amenities", [])),
                            "refundable": bool(item.get("refundable", False)),
                            "score": round(1.0 - (i * 0.02), 4),
                            "rationale": f"Live MCP: {item.get('name', 'Hotel')} INR {item.get('price', 0)}",  # noqa: E501
                            "source": "mcp",
                        }
                    )

        if not ranked:
            logger.warning("hotels_mcp: parsed 0 hotels from response for city=%s", city_name)
            return None

        return SubAgentOutput(
            agent_name=self.name,
            status="ok",
            confidence=0.90,
            data={
                "hotels": ranked,
                "total_searched": len(resource_data) or len(ranked),
                "total_after_filter": len(ranked),
                "source": "hotels_mcp",
            },
            reasoning=(f"Live Hotels MCP search returned {len(ranked)} hotels for {city_name}."),
        )

    @staticmethod
    def _parse_mcp_hotel_data(
        item: Any, index: int, ctx: "SubAgentContext", city_name: str = ""
    ) -> dict[str, Any] | None:
        """Parse a Hotels MCP resource_context_data item into a hotel dict.

        Handles both structured dict items and text string items.
        ``city_name`` is the resolved human-readable city (e.g. "Dharamshala")
        used as fallback location when the MCP item doesn't include one.
        """
        import re as _re

        location_fallback = city_name or ctx.destination
        # Compute nights from check-in/out for per-night → total conversion
        _nights = 1
        if ctx.date_start and ctx.date_end:
            try:
                from datetime import date as _date

                _d1 = _date.fromisoformat(ctx.date_start)
                _d2 = _date.fromisoformat(ctx.date_end)
                _nights = max(1, (_d2 - _d1).days)
            except (ValueError, TypeError):
                _nights = 1

        if isinstance(item, dict):
            ppn = float(item.get("price_per_night", item.get("price", 0)))
            raw_total = item.get("total_price")
            total = float(raw_total) if raw_total is not None else round(ppn * _nights, 2)
            return {
                "hotel_id": str(item.get("id", item.get("hotel_id", f"mcp_{index}"))),
                "name": str(item.get("name", item.get("hotel_name", "Unknown"))),
                "location": str(item.get("location", item.get("city", location_fallback))),
                "stars": int(item.get("stars", item.get("star_rating", 0))),
                "check_in": ctx.date_start,
                "check_out": ctx.date_end,
                "price_per_night": ppn,
                "total_price": total,
                "currency": str(item.get("currency", "INR")),
                "amenities": list(item.get("amenities", [])),
                "refundable": bool(item.get("refundable", False)),
                "score": round(1.0 - (index * 0.02), 4),
                "rationale": f"Live MCP: {item.get('name', 'Hotel')}"
                + (f" INR {ppn:,.0f}/night" if ppn else ""),
                "source": "mcp",
            }
        elif isinstance(item, str):
            # Hotels MCP text format: "Name||ID||Location info||Features..."
            # e.g. "Taj Fort Aguada||200706141609504401||Calangute, 1.2 km...||Free Cancellation||5 Star Rating||..."  # noqa: E501
            parts = [p.strip() for p in item.split("||")]
            name = parts[0] if parts else ""
            hotel_id = parts[1] if len(parts) > 1 else f"mcp_{index}"
            location = ""
            stars = 0
            refundable = False
            price = 0.0
            amenities: list[str] = []
            for part in parts[2:]:
                lower = part.lower()
                # Extract star rating
                star_match = _re.search(r"(\d+)\s*star", lower)
                if star_match:
                    stars = int(star_match.group(1))
                    continue
                # Extract price
                price_match = _re.search(r"[₹]\s*([\d,]+)", part)
                if price_match and "cancellation" not in lower:
                    price = float(price_match.group(1).replace(",", ""))
                    # If the segment says "per night" treat this as per-night price
                    if "per night" in lower or "/night" in lower:
                        pass  # already per-night
                    continue
                # Detect refundable
                if "free cancellation" in lower:
                    refundable = True
                    amenities.append("Free Cancellation")
                    continue
                # Detect amenities
                if any(kw in lower for kw in ("breakfast", "pool", "spa", "wifi", "parking")):
                    amenities.append(part.strip())
                    continue
                # Location (usually has "km" or city-like text)
                if not location and (
                    "km" in lower or "," in part or "beach" in lower or "road" in lower
                ):
                    location = part.strip()

            if not name:
                return None
            # Compute total_price from per-night × nights when possible
            nights = 1
            if ctx.date_start and ctx.date_end:
                try:
                    from datetime import date as _date

                    d1 = _date.fromisoformat(ctx.date_start)
                    d2 = _date.fromisoformat(ctx.date_end)
                    nights = max(1, (d2 - d1).days)
                except (ValueError, TypeError):
                    nights = 1
            total_price = round(price * nights, 2) if price else 0.0
            return {
                "hotel_id": hotel_id,
                "name": name,
                "location": location or location_fallback,
                "stars": stars,
                "check_in": ctx.date_start,
                "check_out": ctx.date_end,
                "price_per_night": price,
                "total_price": total_price,
                "currency": "INR",
                "amenities": amenities,
                "refundable": refundable,
                "score": round(1.0 - (index * 0.02), 4),
                "rationale": f"Live MCP: {name}" + (f" INR {price:,.0f}/night" if price else ""),
                "source": "mcp",
            }
        return None

    def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
        location = ctx.destination
        if not location:
            return SubAgentOutput(
                agent_name=self.name,
                status="partial",
                confidence=0.0,
                reasoning="Cannot search hotels without a destination.",
                gaps=["destination"],
            )

        # Compute budget allocation up-front so MCP results can be budget-aware.
        # When flight cost is known from prior results, reserve it from the hotel budget.
        flight_cost = 0.0
        prior_flights = (
            ctx.prior_results.get("flight_researcher", {}).get("data", {}).get("flights", [])
        )
        if prior_flights:
            flight_cost = float(prior_flights[0].get("price", 0.0))
        hotel_budget = (
            ctx.budget - flight_cost if ctx.budget > 0 and flight_cost > 0 else ctx.budget
        )

        # Try MCP first for real data
        mcp_result = self._try_mcp_search(ctx)
        if mcp_result is not None:
            # Inject budget allocation so callers can surface it to users.
            if hotel_budget > 0:
                mcp_result.data["budget_allocated_for_hotel"] = hotel_budget
            # Apply memory-derived min_hotel_stars filter to MCP results
            mem_min_stars = int(ctx.preferences.get("min_hotel_stars", 0) or 0)
            if mem_min_stars > 0 and mcp_result.data.get("hotels"):
                mcp_result.data["hotels"] = [
                    h
                    for h in mcp_result.data["hotels"]
                    if h.get("stars", 0) >= mem_min_stars or h.get("stars", 0) == 0
                ] or mcp_result.data["hotels"]  # fallback: keep all if filter leaves none
            return mcp_result

        return SubAgentOutput(
            agent_name=self.name,
            status="partial",
            confidence=0.25,
            data={
                "hotels": [],
                "total_searched": 0,
                "total_after_filter": 0,
                "source": "hotels_mcp",
                "budget_allocated_for_hotel": hotel_budget if hotel_budget > 0 else None,
            },
            reasoning="Hotels MCP was unavailable or returned no parseable hotel inventory.",
            gaps=["hotels_mcp_unavailable_or_empty"],
            suggestions=[
                "Try a specific city (e.g., Jaipur, Jodhpur, Udaipur) instead of a broad region.",
                "Retry hotel search with exact check-in/check-out dates.",
            ],
        )


# ── 4. Route Research Agent ─────────────────────────────────────────


class RouteResearchAgent(TravelSubAgent):
    """Midpoint corridor and road-trip stop research."""

    name = "route_researcher"
    description = "Research road-trip corridors and midpoint stopover options"

    def __init__(self) -> None:
        self.advisor = TravelRouteAdvisor()

    def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
        if not ctx.origin or not ctx.destination:
            return SubAgentOutput(
                agent_name=self.name,
                status="partial",
                confidence=0.0,
                reasoning="Need origin and destination for route research.",
                gaps=["origin", "destination"],
            )

        result = self.advisor.recommend_midway_stays(
            origin=ctx.origin,
            destination=ctx.destination,
            date_start=ctx.date_start,
            date_end=ctx.date_end,
            budget_amount=ctx.budget,
            min_hotel_stars=ctx.min_stars,
            max_results=ctx.max_results,
        )
        options = list(result.get("options", []))

        return SubAgentOutput(
            agent_name=self.name,
            status="ok" if options else "partial",
            confidence=0.9 if options else 0.3,
            data={
                "corridor": result.get("corridor"),
                "options": options,
                "supported_corridors": result.get("supported_corridors", []),
            },
            reasoning=(
                f"Found {len(options)} midpoint options on "
                f"corridor {result.get('corridor') or 'unknown'}."
                if options
                else str(result.get("message", "No corridor match."))
            ),
            gaps=[] if options else ["no_corridor_match"],
            suggestions=result.get("supported_corridors", [])[:3],
        )


# ── 5. Plan Combiner Agent ──────────────────────────────────────────


class PlanCombinerAgent(TravelSubAgent):
    """Combines flight + hotel into scored plan combinations.

    Uses results from FlightResearchAgent and HotelResearchAgent
    (from prior_results) to build optimal trip packages.
    """

    name = "plan_combiner"
    description = "Combine flights and hotels into scored trip plan combinations"

    def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
        flights_data = (
            ctx.prior_results.get("flight_researcher", {}).get("data", {}).get("flights", [])
        )
        hotels_data = (
            ctx.prior_results.get("hotel_researcher", {}).get("data", {}).get("hotels", [])
        )

        if not flights_data or not hotels_data:
            missing = []
            if not flights_data:
                missing.append("flights")
            if not hotels_data:
                missing.append("hotels")
            return SubAgentOutput(
                agent_name=self.name,
                status="partial",
                confidence=0.0,
                reasoning=f"Cannot combine plans — missing: {', '.join(missing)}.",
                gaps=missing,
            )

        if ctx.llm_provider is not None:
            output = self._execute_llm(ctx, flights_data, hotels_data)
            if output is not None:
                return output

        return self._execute_heuristic(ctx, flights_data, hotels_data)

    def _execute_llm(
        self, ctx: SubAgentContext, flights_data: list[dict], hotels_data: list[dict]
    ) -> SubAgentOutput | None:
        import json as _json

        # Build context
        traveler_profile = ctx.preferences.get("traveler_profile", "unknown")
        context_lines = [
            f"Traveler Profile: {traveler_profile}",
            f"Budget: {ctx.budget if ctx.budget > 0 else 'unspecified'}",
        ]

        flights_subset = flights_data[:3]
        hotels_subset = hotels_data[:3]

        context_lines.append("Flights:")
        for i, f in enumerate(flights_subset):
            context_lines.append(
                f"[{i}] {f.get('airline', 'Unknown')} at {f.get('departure', 'Unknown')}, INR {f.get('price', 0)}"  # noqa: E501
            )

        context_lines.append("Hotels:")
        for i, h in enumerate(hotels_subset):
            context_lines.append(
                f"[{i}] {h.get('name', 'Unknown')}, {h.get('stars', 0)} stars, INR {h.get('total_price', 0)}"  # noqa: E501
            )

        user = "Context:\n" + "\n".join(f"- {line}" for line in context_lines)

        try:
            runtime = generate_with_prompt(
                ctx.llm_provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="travel.plan_combiner",
                variables={
                    "traveler_profile": traveler_profile,
                    "budget": str(ctx.budget if ctx.budget > 0 else "unspecified"),
                    "flights": "\n".join(
                        f"[{i}] {f.get('airline', 'Unknown')} at {f.get('departure', 'Unknown')}, INR {f.get('price', 0)}"  # noqa: E501
                        for i, f in enumerate(flights_subset)
                    ),
                    "hotels": "\n".join(
                        f"[{i}] {h.get('name', 'Unknown')}, {h.get('stars', 0)} stars, INR {h.get('total_price', 0)}"  # noqa: E501
                        for i, h in enumerate(hotels_subset)
                    ),
                },
                tools=[],
                timeout_s=15.0,
                request_text=ctx.query,
                context_text=user,
                callsite="travel.plan_combiner",
                event_log=ctx.event_log,
            )
            raw = runtime.result.text.strip()
            if raw.startswith("```"):
                raw = raw.strip("`")
                if raw.lower().startswith("json"):
                    raw = raw[4:]
                raw = raw.strip()

            parsed = _json.loads(raw)
            combinations_eval = parsed.get("combinations", [])

            # Map synergy scores back to evaluate function
            synergy_map = {}
            for combo in combinations_eval:
                f_idx = combo.get("flight_index")
                h_idx = combo.get("hotel_index")
                if f_idx is not None and h_idx is not None:
                    synergy_map[(f_idx, h_idx)] = {
                        "score": float(combo.get("synergy_score", 0.5)),
                        "rationale": combo.get("synergy_rationale", ""),
                    }

            return self._execute_heuristic(ctx, flights_data, hotels_data, synergy_map=synergy_map)
        except Exception as e:
            logger.debug("travel.agents: LLM plan combiner failed: %s", e)
            return None

    def _execute_heuristic(
        self,
        ctx: SubAgentContext,
        flights_data: list[dict],
        hotels_data: list[dict],
        synergy_map: dict[tuple[int, int], dict] | None = None,
    ) -> SubAgentOutput:
        # Score combinations
        max_cost = 0.0
        for f in flights_data:
            for h in hotels_data:
                cost = float(f.get("price", 0)) + float(h.get("total_price", 0))
                if cost > max_cost:
                    max_cost = cost

        ranked: list[dict[str, Any]] = []
        for f_idx, f in enumerate(flights_data[: ctx.max_results]):
            for h_idx, h in enumerate(hotels_data[: ctx.max_results]):
                total_cost = float(f.get("price", 0)) + float(h.get("total_price", 0))
                if ctx.budget > 0 and total_cost > ctx.budget:
                    continue

                # Extract LLM synergy if available
                synergy_bonus = 0.0
                synergy_rationale = ""
                if synergy_map and (f_idx, h_idx) in synergy_map:
                    syn_data = synergy_map[(f_idx, h_idx)]
                    synergy_bonus = (syn_data["score"] - 0.5) * 0.15  # Up to +/- 0.075 impact
                    synergy_rationale = f" | Insight: {syn_data['rationale']}"

                # Simple combined scoring
                flight_score = float(f.get("score", 0.5))
                hotel_score = float(h.get("score", 0.5))
                budget_margin = (
                    (ctx.budget - total_cost) / max(ctx.budget, 1.0) if ctx.budget > 0 else 0.5
                )
                combined = (
                    (0.4 * flight_score)
                    + (0.4 * hotel_score)
                    + (0.2 * max(0, budget_margin))
                    + synergy_bonus
                )

                ranked.append(
                    {
                        "plan_id": f"cplan_{uuid.uuid4().hex[:8]}",
                        "flight": f,
                        "hotel": h,
                        "total_cost": round(total_cost, 2),
                        "currency": "INR",
                        "score": round(combined, 4),
                        "score_breakdown": {
                            "flight_score": round(flight_score, 4),
                            "hotel_score": round(hotel_score, 4),
                            "budget_margin": round(budget_margin, 4),
                            "synergy_bonus": round(synergy_bonus, 4),
                        },
                        "rationale": (
                            f"{f.get('airline', '?')} + {h.get('name', '?')}: "
                            f"INR {total_cost:.0f} (score {combined:.3f}){synergy_rationale}"
                        ),
                    }
                )

        ranked.sort(key=lambda r: r["score"], reverse=True)
        top = ranked[: ctx.max_results]

        return SubAgentOutput(
            agent_name=self.name,
            status="ok" if top else "partial",
            confidence=0.88 if top else 0.3,
            data={
                "plans": top,
                "combinations_evaluated": len(ranked),
                "budget_utilization": (
                    round(top[0]["total_cost"] / ctx.budget * 100, 1)
                    if top and ctx.budget > 0
                    else None
                ),
            },
            reasoning=(
                f"Evaluated {len(ranked)} flight+hotel combinations, "
                f"returning top {len(top)} within budget."
            ),
            gaps=[] if top else ["no_valid_combinations"],
        )


# ── 6. Risk Assessment Agent ────────────────────────────────────────


class RiskAssessmentAgent(TravelSubAgent):
    """Lightweight risk assessment without full Monte Carlo persistence."""

    name = "risk_assessor"
    description = "Assess risk factors for travel plan candidates"

    def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
        plans_data = ctx.prior_results.get("plan_combiner", {}).get("data", {}).get("plans", [])
        if not plans_data:
            plans_data = self._fallback_candidates(ctx)
        if not plans_data:
            return SubAgentOutput(
                agent_name=self.name,
                status="partial",
                confidence=0.0,
                reasoning="No plans to assess risk for.",
                gaps=["plans"],
            )

        if ctx.llm_provider is not None:
            output = self._execute_llm(ctx, plans_data)
            if output is not None:
                return output

        return self._execute_heuristic(ctx, plans_data)

    @staticmethod
    def _fallback_candidates(ctx: SubAgentContext) -> list[dict[str, Any]]:
        """Build partial plan candidates when the combiner could not produce packages."""
        flights = ctx.prior_results.get("flight_researcher", {}).get("data", {}).get("flights", [])
        hotels = ctx.prior_results.get("hotel_researcher", {}).get("data", {}).get("hotels", [])

        candidates: list[dict[str, Any]] = []
        for index, flight in enumerate(flights[: ctx.max_results]):
            hotel = hotels[index] if index < len(hotels) else {}
            score = float(flight.get("score", hotel.get("score", 0.5)))
            candidates.append(
                {
                    "plan_id": f"fallback_flight_{index + 1}",
                    "score": score,
                    "flight": flight,
                    "hotel": hotel,
                }
            )
        if candidates:
            return candidates

        for index, hotel in enumerate(hotels[: ctx.max_results]):
            candidates.append(
                {
                    "plan_id": f"fallback_hotel_{index + 1}",
                    "score": float(hotel.get("score", 0.5)),
                    "flight": {},
                    "hotel": hotel,
                }
            )
        return candidates

    def _execute_llm(self, ctx: SubAgentContext, plans_data: list[dict]) -> SubAgentOutput | None:
        import json as _json

        traveler_profile = ctx.preferences.get("traveler_profile", "unknown")
        context_lines = [f"Traveler Profile: {traveler_profile}"]

        subset = plans_data[: ctx.max_results]
        for i, p in enumerate(subset):
            f = p.get("flight", {})
            h = p.get("hotel", {})
            context_lines.append(
                f"[{i}] Flight: {f.get('stops', 0)} stops, refundable={f.get('refundable', False)}. "  # noqa: E501
                f"Hotel: {h.get('stars', 0)} stars, refundable={h.get('refundable', False)}."
            )

        user = "Context:\n" + "\n".join(f"- {line}" for line in context_lines)

        try:
            runtime = generate_with_prompt(
                ctx.llm_provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="travel.risk_assessor",
                variables={
                    "traveler_profile": traveler_profile,
                    "plans": "\n".join(context_lines[1:]),
                },
                tools=[],
                timeout_s=15.0,
                request_text=ctx.query,
                context_text=user,
                callsite="travel.risk_assessor",
                event_log=ctx.event_log,
            )
            raw = runtime.result.text.strip()
            if raw.startswith("```"):
                raw = raw.strip("`")
                if raw.lower().startswith("json"):
                    raw = raw[4:]
                raw = raw.strip()

            parsed = _json.loads(raw)
            assessments_llm = parsed.get("assessments", [])

            llm_map = {}
            for a in assessments_llm:
                idx = a.get("plan_index")
                if idx is not None:
                    llm_map[idx] = a

            return self._execute_heuristic(ctx, plans_data, llm_map=llm_map)
        except Exception as e:
            logger.debug("travel.agents: LLM risk assessor failed: %s", e)
            return None

    def _execute_heuristic(
        self, ctx: SubAgentContext, plans_data: list[dict], llm_map: dict[int, dict] | None = None
    ) -> SubAgentOutput:
        assessed: list[dict[str, Any]] = []
        for i, plan in enumerate(plans_data[: ctx.max_results]):
            flight = plan.get("flight", {})
            hotel = plan.get("hotel", {})
            stops = int(flight.get("stops", 0))
            flight_refundable = bool(flight.get("refundable", False))
            hotel_refundable = bool(hotel.get("refundable", False))

            # Quick risk heuristics
            delay_risk = min(1.0, 0.15 + 0.10 * stops)
            cancel_risk = 0.02
            refund_complexity = 0.5
            if flight_refundable and hotel_refundable:
                refund_complexity = 0.1
            elif flight_refundable or hotel_refundable:
                refund_complexity = 0.3
            elif stops > 0:
                refund_complexity = 0.7

            overall_risk = (0.4 * delay_risk) + (0.3 * cancel_risk) + (0.3 * refund_complexity)
            mitigation = (
                "Consider refundable options to reduce risk."
                if not (flight_refundable and hotel_refundable)
                else "Both components are refundable — low refund risk."
            )

            if llm_map and i in llm_map:
                llm_data = llm_map[i]
                delay_risk = float(llm_data.get("delay_risk", delay_risk))
                cancel_risk = float(llm_data.get("cancel_risk", cancel_risk))
                refund_complexity = float(llm_data.get("refund_complexity", refund_complexity))
                overall_risk = float(llm_data.get("overall_risk", overall_risk))
                mitigation = str(llm_data.get("mitigation", mitigation))

            risk_adjusted_score = float(plan.get("score", 0.5)) - (0.1 * overall_risk)

            risk_level = (
                "low" if overall_risk < 0.25 else ("medium" if overall_risk < 0.5 else "high")
            )

            assessed.append(
                {
                    "plan_id": plan.get("plan_id", ""),
                    "original_score": plan.get("score", 0),
                    "risk_adjusted_score": round(risk_adjusted_score, 4),
                    "risk_level": risk_level,
                    "risk_factors": {
                        "delay_risk": round(delay_risk, 3),
                        "cancel_risk": round(cancel_risk, 3),
                        "refund_complexity": round(refund_complexity, 3),
                        "overall_risk": round(overall_risk, 3),
                    },
                    "mitigation": mitigation,
                }
            )

        assessed.sort(key=lambda a: a["risk_adjusted_score"], reverse=True)

        return SubAgentOutput(
            agent_name=self.name,
            status="ok",
            confidence=0.82,
            data={"risk_assessments": assessed},
            reasoning=(
                f"Assessed {len(assessed)} plans. "
                f"Risk levels: {', '.join(a['risk_level'] for a in assessed[:3])}."
            ),
        )


# ── 7. Budget Optimizer Agent ───────────────────────────────────────


class BudgetOptimizerAgent(TravelSubAgent):
    """Smart budget allocation and optimization."""

    name = "budget_optimizer"
    description = "Optimize budget allocation across trip components"

    def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
        # Use constraint-propagated budget if available
        constraint_budget = ctx.constraints.get("total_budget", 0)
        if constraint_budget > 0:
            total_budget = constraint_budget
            budget_provided = True
        elif ctx.budget > 0:
            total_budget = ctx.budget
            budget_provided = True
        else:
            total_budget = 50000.0
            budget_provided = False

        # Calculate trip days — prefer constraint duration
        constraint_days = ctx.constraints.get("duration_days", 0)
        if constraint_days > 0:
            days = min(14, constraint_days)
        else:
            try:
                start = date.fromisoformat(ctx.date_start[:10])
                end = date.fromisoformat(ctx.date_end[:10])
                days = max(1, min(14, (end - start).days))
            except (ValueError, TypeError):
                days = 3

        lowered = ctx.query.lower()
        is_road_trip = any(tok in lowered for tok in ("road trip", "drive", "self drive"))

        # Adaptive budget split based on style signals
        intent_data = ctx.prior_results.get("intent_analyzer", {}).get("data", {})
        style_signals = intent_data.get("style_signals", [])

        if ctx.llm_provider is not None:
            output = self._execute_llm(
                ctx, total_budget, days, is_road_trip, style_signals, budget_provided
            )
            if output is not None:
                return output

        return self._execute_heuristic(
            ctx, total_budget, days, is_road_trip, style_signals, budget_provided
        )

    def _execute_llm(
        self,
        ctx: SubAgentContext,
        total_budget: float,
        days: int,
        is_road_trip: bool,
        style_signals: list[str],
        budget_provided: bool,
    ) -> SubAgentOutput | None:
        import json as _json

        traveler_profile = ctx.preferences.get("traveler_profile", "unknown")
        user = (
            f"Context:\n"
            f"- Destination: {ctx.destination or 'unknown'}\n"
            f"- Trip duration: {days} days\n"
            f"- Is road trip: {is_road_trip}\n"
            f"- Style signals: {', '.join(style_signals) if style_signals else 'none'}\n"
            f"- Traveler Profile: {traveler_profile}"
        )

        try:
            runtime = generate_with_prompt(
                ctx.llm_provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="travel.budget_optimizer",
                variables={
                    "destination": ctx.destination or "unknown",
                    "days": days,
                    "is_road_trip": is_road_trip,
                    "style_signals": ", ".join(style_signals) if style_signals else "none",
                    "traveler_profile": traveler_profile,
                },
                tools=[],
                timeout_s=15.0,
                request_text=ctx.query,
                context_text=user,
                callsite="travel.budget_optimizer",
                event_log=ctx.event_log,
            )
            raw = runtime.result.text.strip()
            if raw.startswith("```"):
                raw = raw.strip("`")
                if raw.lower().startswith("json"):
                    raw = raw[4:]
                raw = raw.strip()

            parsed = _json.loads(raw)
            split_llm = parsed.get("split", {})

            # Extract and normalize
            split = {}
            total_share = 0.0
            for k, v in split_llm.items():
                val = float(v)
                split[k] = val
                total_share += val

            if total_share > 0:
                for k in split:
                    split[k] = split[k] / total_share
            else:
                return None

            return self._build_output(total_budget, days, style_signals, budget_provided, split)
        except Exception as e:
            logger.debug("travel.agents: LLM budget optimizer failed: %s", e)
            return None

    def _execute_heuristic(
        self,
        ctx: SubAgentContext,
        total_budget: float,
        days: int,
        is_road_trip: bool,
        style_signals: list[str],
        budget_provided: bool,
    ) -> SubAgentOutput:
        if is_road_trip:
            split = {
                "transport_fuel_tolls": 0.25,
                "accommodation": 0.42,
                "food_dining": 0.13,
                "activities": 0.10,
                "emergency_buffer": 0.10,
            }
        elif "luxury" in style_signals:
            split = {
                "flights": 0.30,
                "accommodation": 0.45,
                "food_dining": 0.10,
                "activities": 0.08,
                "local_transport": 0.04,
                "emergency_buffer": 0.03,
            }
        elif "budget" in style_signals:
            split = {
                "flights": 0.40,
                "accommodation": 0.30,
                "food_dining": 0.10,
                "activities": 0.05,
                "local_transport": 0.08,
                "emergency_buffer": 0.07,
            }
        elif "adventure" in style_signals:
            split = {
                "flights": 0.30,
                "accommodation": 0.30,
                "food_dining": 0.10,
                "activities": 0.20,
                "local_transport": 0.05,
                "emergency_buffer": 0.05,
            }
        else:
            split = {
                "flights": 0.35,
                "accommodation": 0.38,
                "food_dining": 0.10,
                "activities": 0.07,
                "local_transport": 0.05,
                "emergency_buffer": 0.05,
            }

        return self._build_output(total_budget, days, style_signals, budget_provided, split)

    def _build_output(
        self,
        total_budget: float,
        days: int,
        style_signals: list[str],
        budget_provided: bool,
        split: dict[str, float],
    ) -> SubAgentOutput:
        rows = []
        for bucket, pct in split.items():
            amount = round(total_budget * pct, 2)
            rows.append(
                {
                    "bucket": bucket,
                    "share_percent": round(pct * 100, 1),
                    "amount": amount,
                    "amount_per_day": round(amount / max(days, 1), 2),
                    "currency": "INR",
                }
            )

        return SubAgentOutput(
            agent_name=self.name,
            status="ok",
            confidence=0.82 if budget_provided else 0.55,
            data={
                "budget_split": rows,
                "total_budget": total_budget,
                "trip_days": days,
                "budget_provided": budget_provided,
                "style_adapted_for": style_signals or ["general"],
            },
            reasoning=(
                f"Allocated INR {total_budget:.0f} across {len(split)} buckets "
                f"for {days}-day trip (style: {', '.join(style_signals) or 'general'})."
            ),
            gaps=[] if budget_provided else ["budget_assumed"],
            suggestions=(
                [
                    "Default budget INR 50000 assumed — provide explicit budget for better optimization."  # noqa: E501
                ]
                if not budget_provided
                else []
            ),
        )


# ── 8. Itinerary Designer Agent ─────────────────────────────────────


class ItineraryDesignerAgent(TravelSubAgent):
    """Day-by-day itinerary planning with adaptive pacing."""

    name = "itinerary_designer"
    description = "Design day-by-day itinerary with adaptive pacing and style"

    def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
        # 1. Prepare shared variables
        destination = ctx.destination
        if not destination:
            return SubAgentOutput(
                agent_name=self.name,
                status="partial",
                confidence=0.0,
                reasoning="Cannot design itinerary without a destination.",
                gaps=["destination"],
            )

        start: date | None = None
        try:
            start = date.fromisoformat(ctx.date_start[:10])
        except (ValueError, TypeError):
            pass

        constraint_days = ctx.constraints.get("duration_days", 0)
        if constraint_days > 0:
            days = min(14, constraint_days)
        else:
            try:
                end = date.fromisoformat(ctx.date_end[:10])
                if start is not None:
                    days = max(1, min(14, (end - start).days))
                else:
                    days = 3
            except (ValueError, TypeError):
                days = 3

        intent_data = ctx.prior_results.get("intent_analyzer", {}).get("data", {})
        style_signals = intent_data.get("style_signals", [])

        hotel_filters = ctx.constraints.get("hotel_filters", [])
        if "beachfront" in hotel_filters and "relaxation" not in style_signals:
            style_signals = list(style_signals) + ["relaxation"]

        if "relaxation" in style_signals:
            pace = "relaxed"
        elif "adventure" in style_signals:
            pace = "active"
        elif "cultural" in style_signals:
            pace = "cultural"
        else:
            pace = "balanced"

        # 2. Try LLM first
        if ctx.llm_provider is not None:
            output = self._execute_llm(ctx, destination, start, days, pace, style_signals)
            if output is not None:
                return output

        # 3. Fallback to heuristic
        return self._execute_heuristic(ctx, destination, start, days, pace, style_signals)

    def _execute_llm(
        self,
        ctx: SubAgentContext,
        destination: str,
        start: date | None,
        days: int,
        pace: str,
        style_signals: list[str],
    ) -> SubAgentOutput | None:
        import json as _json

        # Build a context string giving the LLM as much ammo as possible
        context_lines = [
            f"Destination: {destination}",
            f"Trip duration: {days} days",
            f"Pace requested: {pace}",
            f"Style signals: {', '.join(style_signals) if style_signals else 'none'}",
        ]

        if ctx.budget > 0:
            context_lines.append(f"Total budget: INR {ctx.budget}")

        hotels = ctx.prior_results.get("hotel_researcher", {}).get("data", {}).get("hotels", [])
        hotel_name = "unspecified"
        if hotels:
            hotel_name = hotels[0].get("name", "an unspecified hotel")
            context_lines.append(f"Primary accommodation option: {hotel_name}")

        user = "Context:\n" + "\n".join(f"- {line}" for line in context_lines)

        try:
            runtime = generate_with_prompt(
                ctx.llm_provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="travel.itinerary_designer",
                variables={
                    "destination": destination,
                    "days": days,
                    "pace": pace,
                    "style_signals": ", ".join(style_signals) if style_signals else "none",
                    "budget": f"INR {ctx.budget}" if ctx.budget > 0 else "unspecified",
                    "hotel_name": hotel_name,
                },
                tools=[],
                timeout_s=15.0,
                request_text=ctx.query,
                context_text=user,
                callsite="travel.itinerary_designer",
                event_log=ctx.event_log,
            )
            raw = runtime.result.text.strip()
            if raw.startswith("```"):
                raw = raw.strip("`")
                if raw.lower().startswith("json"):
                    raw = raw[4:]
                raw = raw.strip()

            parsed = _json.loads(raw)
            itinerary = parsed.get("itinerary", [])

            if not itinerary or len(itinerary) != days:
                return None

            # Ensure dates align perfectly with the trip parameters if the LLM hallucinates them
            for idx, item in enumerate(itinerary):
                item["day"] = idx + 1
                item["pace"] = pace
                if start is not None:
                    item["date"] = (start + timedelta(days=idx)).isoformat()
                else:
                    item["date"] = None

            return SubAgentOutput(
                agent_name=self.name,
                status="ok",
                confidence=0.88,
                data={
                    "itinerary": itinerary,
                    "days": days,
                    "pace": pace,
                    "destination": destination,
                },
                reasoning=(
                    f"LLM generated {days}-day {pace} itinerary for {destination} "
                    f"tailored to style signals: {style_signals or ['general']}."
                ),
            )
        except Exception:
            return None

    def _execute_heuristic(
        self,
        ctx: SubAgentContext,
        destination: str,
        start: date | None,
        days: int,
        pace: str,
        style_signals: list[str],
    ) -> SubAgentOutput:
        destination = ctx.destination
        if not destination:
            return SubAgentOutput(
                agent_name=self.name,
                status="partial",
                confidence=0.0,
                reasoning="Cannot design itinerary without a destination.",
                gaps=["destination"],
            )

        # Use constraint-propagated duration if available
        start: date | None = None
        try:
            start = date.fromisoformat(ctx.date_start[:10])
        except (ValueError, TypeError):
            pass
        constraint_days = ctx.constraints.get("duration_days", 0)
        if constraint_days > 0:
            days = min(14, constraint_days)
        else:
            try:
                end = date.fromisoformat(ctx.date_end[:10])
                if start is not None:
                    days = max(1, min(14, (end - start).days))
                else:
                    days = 3
            except (ValueError, TypeError):
                days = 3

        # Detect style from intent analysis
        intent_data = ctx.prior_results.get("intent_analyzer", {}).get("data", {})
        style_signals = intent_data.get("style_signals", [])

        # Incorporate hotel filters for activity matching
        hotel_filters = ctx.constraints.get("hotel_filters", [])
        if "beachfront" in hotel_filters and "relaxation" not in style_signals:
            style_signals = list(style_signals) + ["relaxation"]

        if "relaxation" in style_signals:
            pace = "relaxed"
        elif "adventure" in style_signals:
            pace = "active"
        elif "cultural" in style_signals:
            pace = "cultural"
        else:
            pace = "balanced"

        itinerary: list[dict[str, Any]] = []
        for idx in range(days):
            day_no = idx + 1
            is_first = idx == 0
            is_last = idx == days - 1

            if pace == "relaxed":
                slots = {
                    "morning": "Late breakfast and leisurely start"
                    if not is_first
                    else f"Arrive in {destination}, check in and settle",
                    "afternoon": "Light local exploration, café hopping"
                    if not is_last
                    else "Souvenir shopping, pack",
                    "evening": "Sunset walk, early dinner at local restaurant",
                }
            elif pace == "active":
                slots = {
                    "morning": "Early start: core attraction or outdoor activity"
                    if not is_first
                    else f"Arrive in {destination}, quick orientation walk",
                    "afternoon": "Second attraction, local market, street food",
                    "evening": "Night market or experiential activity"
                    if not is_last
                    else "Final dinner, prep for departure",
                }
            elif pace == "cultural":
                slots = {
                    "morning": "Heritage site or museum visit"
                    if not is_first
                    else f"Arrive in {destination}, heritage orientation",
                    "afternoon": "Local artisan quarter, cultural workshop",
                    "evening": "Traditional performing arts or food trail",
                }
            else:
                slots = {
                    "morning": "Core attraction visit"
                    if not is_first
                    else f"Arrive in {destination}, settle in",
                    "afternoon": "Neighborhood exploration, local lunch",
                    "evening": "Cultural or food experience"
                    if not is_last
                    else "Farewell dinner, pack",
                }

            itinerary.append(
                {
                    "day": day_no,
                    "date": (start + timedelta(days=idx)).isoformat()
                    if start is not None
                    else None,
                    "pace": pace,
                    **{k: f"{v} in {destination}" for k, v in slots.items()},
                }
            )

        return SubAgentOutput(
            agent_name=self.name,
            status="ok",
            confidence=0.80,
            data={
                "itinerary": itinerary,
                "days": days,
                "pace": pace,
                "destination": destination,
            },
            reasoning=(
                f"Designed {days}-day {pace} itinerary for {destination} "
                f"based on style signals: {style_signals or ['general']}."
            ),
        )


# ── 9. Policy Advisor Agent ─────────────────────────────────────────


class PolicyAdvisorAgent(TravelSubAgent):
    """Policy and governance guidance specialist."""

    name = "policy_advisor"
    description = "Provide travel policy, visa, refund, and governance guidance"

    def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
        lowered = ctx.query.lower()
        topics: list[dict[str, Any]] = []

        if any(tok in lowered for tok in ("refund", "cancel")):
            topics.append(
                {
                    "topic": "refund_and_cancellation",
                    "guidance": "Prefer refundable fares. Verify cancellation windows and penalty clauses.",  # noqa: E501
                    "risk_level": "medium",
                    "actionable_steps": [
                        "Compare refund penalty across shortlisted options",
                        "Check cancellation cut-off (typically 24-72h before departure)",
                        "Consider travel insurance for non-refundable bookings",
                    ],
                }
            )
        if any(tok in lowered for tok in ("baggage", "luggage")):
            topics.append(
                {
                    "topic": "baggage_policy",
                    "guidance": "Allowance varies by fare family. Verify cabin and check-in limits.",  # noqa: E501
                    "risk_level": "low",
                    "actionable_steps": [
                        "Confirm included baggage before selecting lowest fare",
                        "Pre-book extra baggage if needed (cheaper than airport rates)",
                    ],
                }
            )
        if any(tok in lowered for tok in ("visa", "passport", "entry")):
            topics.append(
                {
                    "topic": "visa_and_entry",
                    "guidance": "Entry requirements depend on nationality and routing.",
                    "risk_level": "high",
                    "actionable_steps": [
                        "Check official consular guidance 4-6 weeks before travel",
                        "Verify transit visa requirements for layover countries",
                        "Ensure passport validity (6+ months from return date)",
                    ],
                }
            )
        if not topics:
            topics.append(
                {
                    "topic": "general_policy_checklist",
                    "guidance": "Review refundability, baggage, check-in, and ID/visa requirements.",  # noqa: E501
                    "risk_level": "medium",
                    "actionable_steps": [
                        "Run a final policy checklist before booking",
                        "Verify all traveler documents are current",
                    ],
                }
            )

        return SubAgentOutput(
            agent_name=self.name,
            status="ok",
            confidence=0.75,
            data={"policy_topics": topics},
            reasoning=f"Prepared guidance on {len(topics)} policy topic(s).",
        )


# ── 10. Disruption Recovery Agent ───────────────────────────────────


class DisruptionRecoveryAgent(TravelSubAgent):
    """Real-time disruption detection and recovery planning."""

    name = "disruption_recovery"
    description = "Handle flight delays, cancellations, and missed connections"

    def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
        lowered = ctx.query.lower()

        if "cancel" in lowered:
            scenario = "cancellation"
            priority = "critical"
            steps = [
                {
                    "priority": 1,
                    "action": "Capture cancellation notice with timestamp and reference number.",
                },
                {
                    "priority": 2,
                    "action": "Request full refund or no-cost re-accommodation from carrier.",
                },
                {"priority": 3, "action": "Compare alternate departures within 24 hours."},
                {
                    "priority": 4,
                    "action": "Re-check hotel check-in policy for late/revised arrival.",
                },
                {
                    "priority": 5,
                    "action": "File compensation claim if applicable (EU261 / local equivalent).",
                },
            ]
        elif "missed connection" in lowered or "missed" in lowered:
            scenario = "missed_connection"
            priority = "high"
            steps = [
                {
                    "priority": 1,
                    "action": "Contact carrier support desk for protection on next segment.",
                },
                {"priority": 2, "action": "Request interline transfer and baggage tracking."},
                {"priority": 3, "action": "Evaluate overnight stay compensation eligibility."},
                {"priority": 4, "action": "Re-sequence itinerary and notify downstream services."},
            ]
        else:
            scenario = "delay"
            priority = "medium"
            steps = [
                {"priority": 1, "action": "Check updated departure gate/time and delay reason."},
                {"priority": 2, "action": "Reconfirm onward connection feasibility."},
                {
                    "priority": 3,
                    "action": "Trigger rebooking if connection risk crosses threshold.",
                },
                {"priority": 4, "action": "Notify hotel/transport about revised ETA."},
            ]

        return SubAgentOutput(
            agent_name=self.name,
            status="ok",
            confidence=0.85,
            data={
                "scenario": scenario,
                "priority": priority,
                "recovery_steps": steps,
            },
            reasoning=f"Prepared {scenario} recovery plan with {len(steps)} action steps.",
        )


# ── 11. Destination Discovery Agent ──────────────────────────────────

_DESTINATION_LIBRARY: tuple[dict[str, Any], ...] = (
    {
        "city": "Goa",
        "country": "India",
        "themes": ("beach", "relax", "nightlife"),
        "trip_type": "leisure",
        "best_months": "October-March",
        "estimated_budget": 45000.0,
    },
    {
        "city": "Jaipur",
        "country": "India",
        "themes": ("culture", "heritage", "food"),
        "trip_type": "culture",
        "best_months": "October-March",
        "estimated_budget": 38000.0,
    },
    {
        "city": "Kochi",
        "country": "India",
        "themes": ("backwaters", "relax", "culture"),
        "trip_type": "leisure",
        "best_months": "September-March",
        "estimated_budget": 42000.0,
    },
    {
        "city": "Manali",
        "country": "India",
        "themes": ("mountains", "adventure", "nature"),
        "trip_type": "adventure",
        "best_months": "October-February",
        "estimated_budget": 36000.0,
    },
    {
        "city": "Rishikesh",
        "country": "India",
        "themes": ("adventure", "wellness", "spiritual"),
        "trip_type": "adventure",
        "best_months": "September-April",
        "estimated_budget": 30000.0,
    },
    {
        "city": "Bengaluru",
        "country": "India",
        "themes": ("city", "food", "workation"),
        "trip_type": "city",
        "best_months": "Year-round",
        "estimated_budget": 34000.0,
    },
)


class DestinationDiscoveryAgent(TravelSubAgent):
    """Suggest destinations based on style, budget, and season signals."""

    name = "destination_discoverer"
    description = "Discover and rank destinations by style preferences and budget fit"

    def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
        lowered = ctx.query.lower()
        intent_data = ctx.prior_results.get("intent_analyzer", {}).get("data", {})
        style_signals = set(intent_data.get("style_signals", []))

        # Also extract from query directly
        theme_tokens = {
            "beach": "beach",
            "mountain": "mountains",
            "hill": "mountains",
            "culture": "culture",
            "adventure": "adventure",
            "spiritual": "spiritual",
            "city": "city",
            "workation": "workation",
            "relax": "relax",
        }
        for token, canon in theme_tokens.items():
            if token in lowered:
                style_signals.add(canon)

        # Also extract from memory context
        for mem in ctx.memory_context:
            mem_low = mem.lower()
            for token, canon in theme_tokens.items():
                if token in mem_low:
                    style_signals.add(canon)

        options: list[dict[str, Any]] = []
        for row in _DESTINATION_LIBRARY:
            theme_overlap = len(style_signals.intersection(set(row["themes"])))
            budget_fit = 0.7
            if ctx.budget > 0:
                budget_fit = max(0.0, 1.0 - (float(row["estimated_budget"]) / max(ctx.budget, 1.0)))
            score = (0.6 * min(1.0, theme_overlap)) + (0.4 * budget_fit)
            options.append(
                {
                    "city": row["city"],
                    "country": row["country"],
                    "themes": list(row["themes"]),
                    "trip_type": row["trip_type"],
                    "best_months": row["best_months"],
                    "estimated_budget": row["estimated_budget"],
                    "currency": "INR",
                    "score": round(score, 4),
                    "rationale": (
                        f"{row['city']} matches {', '.join(row['themes'])} — "
                        f"INR {row['estimated_budget']:.0f} estimated."
                    ),
                }
            )
        options.sort(key=lambda o: o["score"], reverse=True)
        top = options[: ctx.max_results]

        return SubAgentOutput(
            agent_name=self.name,
            status="ok" if top else "partial",
            confidence=0.75,
            data={
                "destinations": top,
                "style_signals_used": sorted(style_signals),
            },
            reasoning=(
                f"Ranked {len(options)} destinations for style "
                f"{', '.join(sorted(style_signals)) or 'general'}."
            ),
        )


# ── 12. Synthesis Agent ──────────────────────────────────────────────


class SynthesisAgent(TravelSubAgent):
    """Summarize multi-agent outputs into a coherent narrative.

    Uses the LLM provider (if available) or falls back to template-based
    synthesis from all prior sub-agent results.
    """

    name = "synthesizer"
    description = "Generate a cohesive natural-language summary from all sub-agent outputs"

    def __init__(self, llm: Any = None):
        self._llm = llm  # brain.providers.LLMProvider or None

    def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
        # Collect reasoning from all prior agents
        agent_summaries: list[str] = []
        for agent_name, result in ctx.prior_results.items():
            if agent_name == "intent_analyzer":
                continue
            reasoning = result.get("reasoning", "")
            if reasoning:
                agent_summaries.append(f"- {agent_name}: {reasoning}")

        intent_data = ctx.prior_results.get("intent_analyzer", {}).get("data", {})
        style = ", ".join(intent_data.get("style_signals", [])) or "general"
        complexity = intent_data.get("complexity", "simple")

        # Try LLM synthesis if provider is available
        if self._llm is not None and agent_summaries:
            try:
                summary = self._llm_synthesize(ctx, agent_summaries, style, complexity)
                return SubAgentOutput(
                    agent_name=self.name,
                    status="ok",
                    confidence=0.9,
                    data={"summary": summary, "method": "llm"},
                    reasoning="LLM-generated narrative summary.",
                )
            except Exception:
                pass  # Fall back to template

        # Template-based synthesis
        parts: list[str] = []
        if ctx.origin and ctx.destination:
            parts.append(f"For your {style} trip from {ctx.origin} to {ctx.destination}")
        elif ctx.destination:
            parts.append(f"For your {style} trip to {ctx.destination}")
        else:
            parts.append(f"For your {style} travel request")

        if ctx.budget > 0:
            parts.append(f"with a budget of INR {ctx.budget:,.0f}")

        parts.append(f"I analyzed {len(ctx.prior_results)} dimensions")

        # Add specifics from agents
        plan_data = ctx.prior_results.get("plan_combiner", {}).get("data", {})
        if plan_data.get("plans"):
            parts.append(f"and found {len(plan_data['plans'])} trip plan options")

        risk_data = ctx.prior_results.get("risk_assessor", {}).get("data", {})
        if risk_data.get("risk_assessments"):
            low_risk = sum(1 for a in risk_data["risk_assessments"] if a.get("risk_level") == "low")
            parts.append(f"({low_risk} low-risk)")

        hotel_data = ctx.prior_results.get("hotel_researcher", {}).get("data", {})
        if hotel_data.get("hotels"):
            parts.append(f"across {len(hotel_data['hotels'])} hotels")

        flight_data = ctx.prior_results.get("flight_researcher", {}).get("data", {})
        if flight_data.get("flights"):
            parts.append(f"and {len(flight_data['flights'])} flights")

        narrative = " ".join(parts) + "."

        return SubAgentOutput(
            agent_name=self.name,
            status="ok",
            confidence=0.75,
            data={
                "summary": narrative,
                "method": "template",
                "agent_count": len(agent_summaries),
            },
            reasoning=narrative,
        )

    def _llm_synthesize(
        self,
        ctx: SubAgentContext,
        agent_summaries: list[str],
        style: str,
        complexity: str,
    ) -> str:
        findings_text = "\n".join(agent_summaries)
        runtime = generate_with_prompt(
            self._llm,
            prompt_store=_PROMPT_STORE,
            prompt_id="travel.synthesizer.summary",
            variables={
                "style": style,
                "complexity": complexity,
                "query": ctx.query,
                "agent_findings": findings_text,
            },
            tools=[],
            request_text=ctx.query,
            context_text=findings_text,
            callsite="travel.synthesizer.summary",
            event_log=ctx.event_log,
        )
        return runtime.result.text.strip()


# ── Agent Registry ──────────────────────────────────────────────────


# ── 13. Web Verification Agent ───────────────────────────────────────


class WebVerificationAgent(TravelSubAgent):
    """Verify travel recommendations against live web data via Google ADK search.

    Uses ``brain.web.ADKSearchClient`` to ground local planning outputs
    with real-time pricing, availability, and alerts.  Gracefully degrades
    when web search is unavailable (no API key or ADK not installed).
    """

    name = "web_verifier"
    description = "Verify travel plans against live web data for pricing and availability"

    def __init__(self, web_search_client: Any = None):
        self._client = web_search_client  # ADKSearchClient or None

    def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
        try:
            return self._execute_inner(ctx)
        except Exception as exc:
            return SubAgentOutput(
                agent_name=self.name,
                status="partial",
                confidence=0.0,
                reasoning=f"Web verification skipped: {exc}",
                gaps=["web_verifier_error"],
            )

    def _execute_inner(self, ctx: SubAgentContext) -> SubAgentOutput:
        if self._client is None:
            return SubAgentOutput(
                agent_name=self.name,
                status="partial",
                confidence=0.0,
                reasoning="Web search client not available — skipping live verification.",
                gaps=["web_search_unavailable"],
                suggestions=["Set GOOGLE_API_KEY to enable live price verification."],
            )

        # Check availability
        available, reason = False, "unknown"
        try:
            available, reason = self._client.is_available()
        except Exception:
            pass

        if not available:
            return SubAgentOutput(
                agent_name=self.name,
                status="partial",
                confidence=0.0,
                reasoning=f"Web search unavailable: {reason}",
                gaps=["web_search_unavailable"],
                suggestions=["Set GOOGLE_API_KEY and install google-adk."],
            )

        # Build targeted verification queries from prior agent results
        queries = self._build_verification_queries(ctx)
        if not queries:
            return SubAgentOutput(
                agent_name=self.name,
                status="ok",
                confidence=0.5,
                reasoning="No specific items to verify against live web data.",
                data={"verifications": [], "query_count": 0},
            )

        verifications: list[dict[str, Any]] = []
        sources: list[dict[str, str]] = []
        for vq in queries[:3]:  # Limit to 3 web searches for latency
            try:
                result = self._client.search(vq["query"])
                verifications.append(
                    {
                        "aspect": vq["aspect"],
                        "query": vq["query"],
                        "answer": result.answer_text[:500],
                        "source_count": len(result.sources),
                        "sources": result.sources[:3],
                    }
                )
                sources.extend(result.sources[:3])
            except Exception as exc:
                verifications.append(
                    {
                        "aspect": vq["aspect"],
                        "query": vq["query"],
                        "answer": f"Search failed: {exc}",
                        "source_count": 0,
                        "sources": [],
                    }
                )

        return SubAgentOutput(
            agent_name=self.name,
            status="ok",
            confidence=0.7,
            data={
                "verifications": verifications,
                "query_count": len(queries),
                "executed_count": len(verifications),
                "total_sources": len(sources),
                "web_sources": sources[:8],
            },
            reasoning=(
                f"Verified {len(verifications)} aspect(s) against live web data "
                f"with {len(sources)} source(s)."
            ),
        )

    @staticmethod
    def _build_verification_queries(ctx: SubAgentContext) -> list[dict[str, str]]:
        """Build targeted web search queries from prior sub-agent results."""
        queries: list[dict[str, str]] = []

        # Verify top flight recommendation
        flight_data = ctx.prior_results.get("flight_researcher", {}).get("data", {})
        flights = flight_data.get("flights", [])
        if flights:
            top = flights[0]
            airline = top.get("airline", "")
            origin = top.get("origin", ctx.origin)
            dest = top.get("destination", ctx.destination)
            if airline and origin and dest:
                queries.append(
                    {
                        "aspect": "flight_pricing",
                        "query": (
                            f"{airline} flights {origin} to {dest} "
                            f"{ctx.date_start} price availability"
                        ),
                    }
                )

        # Verify top hotel recommendation
        hotel_data = ctx.prior_results.get("hotel_researcher", {}).get("data", {})
        hotels = hotel_data.get("hotels", [])
        if hotels:
            top = hotels[0]
            name = top.get("name", "")
            location = top.get("location", ctx.destination)
            if name:
                queries.append(
                    {
                        "aspect": "hotel_availability",
                        "query": (
                            f"{name} {location} rates {ctx.date_start} to {ctx.date_end} "
                            f"availability booking"
                        ),
                    }
                )

        # Verify destination weather/alerts
        if ctx.destination:
            date_hint = ctx.date_start[:7] if len(ctx.date_start) >= 7 else ""
            queries.append(
                {
                    "aspect": "destination_conditions",
                    "query": (
                        f"{ctx.destination} travel conditions weather alerts {date_hint}".strip()
                    ),
                }
            )

        return queries


# ── Agent Registry ──────────────────────────────────────────────────


TRAVEL_SUB_AGENTS: dict[str, TravelSubAgent] = {
    "intent_analyzer": IntentAnalyzerAgent(),
    "flight_researcher": FlightResearchAgent(),
    "hotel_researcher": HotelResearchAgent(),
    "route_researcher": RouteResearchAgent(),
    "plan_combiner": PlanCombinerAgent(),
    "risk_assessor": RiskAssessmentAgent(),
    "budget_optimizer": BudgetOptimizerAgent(),
    "itinerary_designer": ItineraryDesignerAgent(),
    "policy_advisor": PolicyAdvisorAgent(),
    "disruption_recovery": DisruptionRecoveryAgent(),
    "destination_discoverer": DestinationDiscoveryAgent(),
    "synthesizer": SynthesisAgent(),
    "web_verifier": WebVerificationAgent(),
}
