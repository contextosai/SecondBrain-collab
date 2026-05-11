"""Trip Pack Builder — generates the hero one-page shareable trip pack.

The TripPack is the stage-worthy output artifact:
  • Day-by-day itinerary (pace-aware, personalised for any destination)
  • Flight + hotel summary
  • Food guide filtered for dietary preference
  • Check-in / check-out notes (early arrival, luggage storage …)
  • Emergency info (police, ambulance, tourist helpline)
  • Rendered markdown for sharing (copy-paste / PDF export)

Generation strategy
-------------------
``TripPackBuilder.build()`` tries an LLM call first.  The LLM generates a
fully personalised pack for **any destination** — not just the four cities in
the hardcoded knowledge base.  If the LLM is unavailable or returns invalid
JSON the method falls back transparently to the template path (``_FOOD_GUIDES``,
``_ACTIVITIES_BY_DEST``, ``_render_markdown``).
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import date, timedelta
from typing import Any

from brain.eval.prompt_runtime import generate_with_prompt
from brain.prompts import PromptStore

from .schemas import (
    ConciergePreferences,
    EmergencyInfo,
    ItineraryDay,
    TripPack,
)

logger = logging.getLogger(__name__)
_PROMPT_STORE = PromptStore(allow_overrides=False)


# ── Destination knowledge base ────────────────────────────────────────────────

_FOOD_GUIDES: dict[str, dict[str, list[str]]] = {
    "dharamshala": {
        "vegetarian": [
            "Mcleod Ganj: Tibet Kitchen, Jimmy's Italian Café (famous for veg pasta)",
            "Tibetan thukpa (noodle soup) and momos — widely vegetarian-friendly",
            "Lung Ta Japanese Restaurant (Mcleod Ganj) — all-veg menu",
            "Avoid non-veg stalls near Lower Dharamshala bus stand",
        ],
        "any": [
            "Mcleod Ganj main square: wide range of cafes, Indian & Tibetan cuisine",
            "Nick's Italian Kitchen for wood-fired pizzas",
            "Try local dhabas for butter naan + dal makhani (budget-friendly)",
        ],
    },
    "rishikesh": {
        "vegetarian": [
            "Entire city is vegetarian and alcohol-free",
            "Little Buddha Café (German Bakery area) — healthy bowls & smoothies",
            "Madras Café — iconic South Indian breakfasts",
            "Street food: aloo puri, chole bhature, samosa chaat — all veg",
        ],
        "any": [
            "Rishikesh is a vegetarian city — no meat or alcohol served",
            "Chotiwala Restaurant — famous thali, est. 1958",
            "Devraj Coffee Corner for riverside chai",
        ],
    },
    "goa": {
        "vegetarian": [
            "Café Bhonsle (Panaji) — Goan thali with veg options",
            "Gunpowder (Assagao) — South Indian vegetarian menu",
            "Most beach shacks offer veg thali and fresh fruit plates",
            "Avoid shack menus during peak season — cross-contamination risk; ask explicitly",
        ],
        "any": [
            "Seafood is fresh and cheap at Margao fish market area",
            "North Goa: beach shacks at Calangute/Baga for Goan fish curry",
            "Panjim: Ritz Classic for authentic Goan pork vindaloo",
        ],
    },
    "manali": {
        "vegetarian": [
            "Johnson's Café — mountain views, veg-friendly menu",
            "Café 1947 (Old Manali) — Israeli/veg café culture",
            "Local dhabas in Old Manali serve dal-rice + rajma chawal",
        ],
        "any": [
            "Drifters' Inn (Old Manali) — backpacker favourite",
            "Momos and thukpa at Tibetan joints in the main bazaar",
        ],
    },
}

_DEFAULT_FOOD_GUIDE: dict[str, list[str]] = {
    "vegetarian": [
        "Search 'pure veg restaurants near [hotel name]' on Google Maps",
        "Look for FSSAI-certified 'Pure Veg' signs at restaurants",
        "Hotel breakfast is usually safe — confirm with staff",
    ],
    "vegan": [
        "Ask for 'no dairy, no eggs' — use local language phrase if helpful",
        "Fresh fruit stalls and coconut water are widely available",
        "Look for Jain restaurants which are often vegan-compatible",
    ],
    "jain": [
        "Jain restaurants are available in most Indian cities",
        "Confirm no root vegetables (onion, garlic, potato) with staff",
        "Carry 'Jain food' card in local language when unsure",
    ],
    "any": [
        "Local food markets (bazaars) are great for authentic cheap eats",
        "Hotel concierge can recommend good local options",
    ],
}

_ACTIVITIES_BY_DEST: dict[str, list[str]] = {
    "dharamshala": [
        "Visit Namgyal Monastery (Dalai Lama's residence)",
        "Trek to Triund peak (6 km, 3–4 hours one-way)",
        "Visit Bhagsu Nag waterfall and café strip",
        "Explore Norbulingka Institute (Tibetan arts)",
        "Attend morning/evening prayer at a monastery",
        "Pottery and singing-bowl workshop in Mcleod Ganj",
    ],
    "rishikesh": [
        "Attend Ganga Aarti at Triveni Ghat (sunrise & sunset)",
        "White-water rafting on the Ganges (Grade 3–4)",
        "Walk across Lakshman Jhula suspension bridge",
        "Yoga class at one of 200+ ashrams",
        "Visit Beatles Ashram (Chaurasi Kutia) ruins",
        "Bungee jumping at Jumpin Heights",
    ],
    "goa": [
        "Sunrise at Palolem or Agonda beach (South Goa)",
        "Cruise on the Mandovi River at sunset",
        "Explore Old Goa churches (UNESCO heritage)",
        "Spice plantation tour with Goan lunch",
        "Scooter rental for self-guided North/South Goa day-trip",
        "Night market at Anjuna (Wednesday) or Arpora (Saturday)",
    ],
    "manali": [
        "Visit Rohtang Pass (permit required; book 1 day ahead)",
        "Solang Valley cable car and snow activities",
        "Hadimba Devi Temple (forest setting)",
        "Old Manali walk: street cafes, local market, Van Vihar",
        "Paragliding over Kullu Valley",
        "Rafting on Beas River (April–June only)",
    ],
}

_DEFAULT_ACTIVITIES = [
    "Explore the old town / heritage area",
    "Visit top-rated local market",
    "Day hike or nature walk near accommodation",
    "Sunset viewpoint or lakeside stroll",
    "Sample local cuisine at a recommended restaurant",
]

_EMERGENCY_INFO: dict[str, dict[str, str]] = {
    "dharamshala": {
        "hospital": "Zonal Hospital Dharamshala: +91-1892-222844",
        "notes": "Nearest trauma centre: IGMC Shimla (3 h drive)",
    },
    "rishikesh": {
        "hospital": "AIIMS Rishikesh: +91-135-2462900",
        "notes": "AIIMS is a fully equipped national hospital",
    },
    "goa": {
        "hospital": "Goa Medical College, Panaji: +91-832-2458727",
        "notes": "Apollo Clinic in Panaji for non-emergencies",
    },
    "manali": {
        "hospital": "Lady Willingdon Hospital Manali: +91-1902-252370",
        "notes": "Carry altitude sickness medication above 3 000 m",
    },
}


def _init_llm() -> Any:
    try:
        from brain.config import get_settings
        from brain.providers import make_provider

        settings = get_settings()
        provider_name = (
            settings.resilience.providers[0] if settings.resilience.providers else "openai"
        )
        return make_provider(provider_name, model=None)
    except Exception:
        return None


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


class TripPackBuilder:
    """Builds a TripPack from flights + hotels + user preferences."""

    def __init__(self, *, llm: Any | None = None, event_log: Any | None = None) -> None:
        self._llm: Any = _init_llm() if llm is None else llm
        self._event_log = event_log

    def _generate_with_llm(
        self,
        flights: list[Any],
        hotels: list[Any],
        preferences: ConciergePreferences,
        origin: str,
        destination: str,
        date_start: str,
        date_end: str,
    ) -> TripPack | None:
        """Generate a personalized TripPack via LLM; return None on failure."""
        if self._llm is None:
            return None
        try:
            flight_summary = self._flight_summary(flights)
            hotel_summary = self._hotel_summary(hotels)
            context_text = json.dumps(
                {
                    "preferences": preferences.to_dict(),
                    "flight_summary": flight_summary,
                    "hotel_summary": hotel_summary,
                },
                sort_keys=True,
            )
            runtime = generate_with_prompt(
                self._llm,
                prompt_store=_PROMPT_STORE,
                prompt_id="travel.concierge.trip_pack",
                variables={
                    "origin": origin,
                    "destination": destination,
                    "date_start": date_start,
                    "date_end": date_end,
                    "dietary": preferences.dietary,
                    "travel_pace": preferences.travel_pace,
                    "hotel_style": preferences.hotel_style,
                    "low_hassle": str(preferences.low_hassle).lower(),
                    "flight_summary": flight_summary,
                    "hotel_summary": hotel_summary,
                },
                tools=[],
                request_text=(
                    f"Trip pack for {origin} to {destination} from {date_start} to {date_end}"
                ),
                context_text=context_text,
                callsite="travel.concierge.trip_pack",
                event_log=self._event_log,
            )
            data = _parse_llm_json(runtime.result.text or "")
            if not data or "itinerary" not in data:
                return None

            trip_id = uuid.uuid4().hex[:12]
            title = f"{origin} → {destination} Trip Pack"
            total_cost = self._total_cost(flights, hotels)
            emergency_info = self._emergency_info(destination.lower().split(",")[0].strip())

            # Build itinerary from LLM data
            itinerary: list[ItineraryDay] = []
            for raw_day in data.get("itinerary", []):
                if not isinstance(raw_day, dict):
                    continue
                itinerary.append(
                    ItineraryDay(
                        day=int(raw_day.get("day", len(itinerary) + 1)),
                        date=str(raw_day.get("date", "")),
                        activities=tuple(raw_day.get("activities", [])),
                        meals=tuple(raw_day.get("meals", [])),
                        accommodation=str(raw_day.get("accommodation", "")),
                        transport=str(raw_day.get("transport", "")),
                        notes=str(raw_day.get("notes", "")),
                    )
                )

            food_guide = tuple(data.get("food_guide", []))
            check_in_notes = tuple(data.get("check_in_notes", []))
            shareable_markdown = str(data.get("shareable_markdown", ""))

            pack = TripPack(
                trip_id=trip_id,
                title=title,
                origin=origin,
                destination=destination,
                date_start=date_start,
                date_end=date_end,
                itinerary=tuple(itinerary),
                flight_summary=flight_summary,
                hotel_summary=hotel_summary,
                food_guide=food_guide,
                check_in_notes=check_in_notes,
                emergency_info=emergency_info,
                total_cost=total_cost,
            )
            if shareable_markdown:
                object.__setattr__(pack, "shareable_text", shareable_markdown)
            else:
                md = self._render_markdown(pack)
                object.__setattr__(pack, "shareable_text", md)
            logger.debug("concierge.trip_pack: LLM generated pack for %s", destination)
            return pack
        except Exception as exc:
            logger.debug("concierge.trip_pack: LLM generation failed: %s", exc)
            return None

    def build(
        self,
        flights: list[Any],
        hotels: list[Any],
        preferences: ConciergePreferences,
        origin: str,
        destination: str,
        date_start: str,
        date_end: str,
        budget: float = 0.0,
    ) -> TripPack:
        llm_pack = self._generate_with_llm(
            flights, hotels, preferences, origin, destination, date_start, date_end
        )
        if llm_pack is not None:
            return llm_pack

        trip_id = uuid.uuid4().hex[:12]
        dest_key = destination.lower().split(",")[0].strip()

        itinerary = self._build_itinerary(dest_key, date_start, date_end, hotels, preferences)
        food_guide = tuple(self._food_guide(dest_key, preferences))
        check_in_notes = tuple(self._check_in_notes(flights, hotels))
        emergency_info = self._emergency_info(dest_key)
        flight_summary = self._flight_summary(flights)
        hotel_summary = self._hotel_summary(hotels)
        total_cost = self._total_cost(flights, hotels)
        title = f"{origin} → {destination} Trip Pack"

        pack = TripPack(
            trip_id=trip_id,
            title=title,
            origin=origin,
            destination=destination,
            date_start=date_start,
            date_end=date_end,
            itinerary=tuple(itinerary),
            flight_summary=flight_summary,
            hotel_summary=hotel_summary,
            food_guide=food_guide,
            check_in_notes=check_in_notes,
            emergency_info=emergency_info,
            total_cost=total_cost,
        )
        # Inject shareable markdown (frozen dataclass, use object.__setattr__)
        md = self._render_markdown(pack)
        object.__setattr__(pack, "shareable_text", md)
        return pack

    # ── Day-by-day itinerary ──────────────────────────────────────────────────

    def _build_itinerary(
        self,
        dest_key: str,
        date_start: str,
        date_end: str,
        hotels: list[Any],
        preferences: ConciergePreferences,
    ) -> list[ItineraryDay]:
        activities = _ACTIVITIES_BY_DEST.get(dest_key, _DEFAULT_ACTIVITIES)
        pace_limit = {"slow": 2, "moderate": 3, "fast": 5}.get(preferences.travel_pace, 3)
        hotel_name = _hotel_name(hotels[0]) if hotels else ""
        days = _date_range(date_start, date_end)
        itinerary: list[ItineraryDay] = []

        for i, d in enumerate(days):
            day_activities: list[str] = []
            transport = ""
            notes = ""

            if i == 0:
                day_activities.append("Arrive and check in")
                transport = "Flight / transfer to hotel"
                notes = "Keep hotel check-in confirmation ready. Standard check-in 14:00."
            elif i == len(days) - 1:
                day_activities.append("Hotel checkout by 12:00")
                day_activities.append("Last-minute shopping / café stop")
                transport = "Transfer to airport"
                notes = "Arrive at airport ≥ 2 h before departure."
            else:
                start = (i - 1) * pace_limit
                day_activities = activities[start : start + pace_limit] or activities[:pace_limit]

            meal_guide = self._food_guide(dest_key, preferences)
            meals = tuple(meal_guide[:2]) if meal_guide else ()

            itinerary.append(
                ItineraryDay(
                    day=i + 1,
                    date=str(d),
                    activities=tuple(day_activities),
                    meals=meals,
                    accommodation=hotel_name,
                    transport=transport,
                    notes=notes,
                )
            )

        return itinerary

    # ── Food guide ────────────────────────────────────────────────────────────

    def _food_guide(self, dest_key: str, preferences: ConciergePreferences) -> list[str]:
        dest_guide = _FOOD_GUIDES.get(dest_key, {})
        dietary = preferences.dietary

        # Try exact dietary match, then "any", then global default
        tips = (
            dest_guide.get(dietary)
            or dest_guide.get("any")
            or _DEFAULT_FOOD_GUIDE.get(dietary)
            or _DEFAULT_FOOD_GUIDE["any"]
        )
        return list(tips)

    # ── Check-in notes ────────────────────────────────────────────────────────

    def _check_in_notes(self, flights: list[Any], hotels: list[Any]) -> list[str]:
        notes: list[str] = []
        # Arrival note
        if flights:
            arr = _arrival_str(flights[0])
            notes.append(
                f"Flight arrives: {arr}. "
                "Standard hotel check-in is 14:00 — request early check-in or luggage storage."
            )
        # Hotel check-in
        if hotels:
            h = hotels[0]
            name = _hotel_name(h)
            notes.append(f"Hotel: {name}. Carry printed/digital booking confirmation + photo ID.")
        # Airport note
        notes.append("Arrive at departure airport at least 2 hours before your flight.")
        # Valuables
        notes.append(
            "Keep digital copies of passport, tickets, and hotel vouchers in cloud storage."
        )
        return notes

    # ── Emergency info ────────────────────────────────────────────────────────

    def _emergency_info(self, dest_key: str) -> EmergencyInfo:
        info = _EMERGENCY_INFO.get(dest_key, {})
        return EmergencyInfo(
            hospital=info.get("hospital", ""),
            notes=info.get("notes", ""),
        )

    # ── Summaries ─────────────────────────────────────────────────────────────

    def _flight_summary(self, flights: list[Any]) -> str:
        if not flights:
            return "No flight booked."
        f = flights[0]
        airline = _attr(f, "airline", "—")
        origin = _attr(f, "origin", "?")
        dest = _attr(f, "destination", "?")
        dep = _attr(f, "departure", "?")
        arr = _attr(f, "arrival", "?")
        price = _attr(f, "price", 0)
        stops = _attr(f, "stops", 0)
        stop_label = "direct" if stops == 0 else f"{stops} stop(s)"
        return (
            f"{airline} | {origin} → {dest} | {dep[:10] if dep else '?'} "
            f"| Dep {dep[11:16] if len(dep) > 11 else dep} → Arr {arr[11:16] if len(arr) > 11 else arr} "  # noqa: E501
            f"| {stop_label} | ₹{price:,.0f}"
        )

    def _hotel_summary(self, hotels: list[Any]) -> str:
        if not hotels:
            return "No hotel booked."
        h = hotels[0]
        name = _hotel_name(h)
        stars = _attr(h, "stars", 0)
        pn = _attr(h, "price_per_night", 0)
        total = _attr(h, "total_price", 0)
        refund = _attr(h, "refundable", False)
        refund_label = "refundable" if refund else "non-refundable"
        return (
            f"{name} | {'★' * int(stars)} | ₹{pn:,.0f}/night | Total ₹{total:,.0f} | {refund_label}"
        )

    def _total_cost(self, flights: list[Any], hotels: list[Any]) -> float:
        fc = float(_attr(flights[0], "price", 0)) if flights else 0.0
        hc = float(_attr(hotels[0], "total_price", 0)) if hotels else 0.0
        return fc + hc

    # ── Shareable markdown ────────────────────────────────────────────────────

    def _render_markdown(self, pack: TripPack) -> str:
        lines: list[str] = [
            f"# ✈️ {pack.title}",
            f"**{pack.date_start}  →  {pack.date_end}**",
            "",
            "---",
            "",
            "## 🛫 Flight",
            pack.flight_summary,
            "",
            "## 🏨 Hotel",
            pack.hotel_summary,
            "",
            f"**Estimated total: ₹{pack.total_cost:,.0f}**",
            "",
            "---",
            "",
            "## 📅 Itinerary",
        ]
        for day in pack.itinerary:
            lines.append(f"\n### Day {day.day} — {day.date}")
            if day.transport:
                lines.append(f"🚗 **Transport:** {day.transport}")
            for act in day.activities:
                lines.append(f"- {act}")
            if day.meals:
                lines.append(f"\n🍽️ **Food:** {'; '.join(day.meals)}")
            if day.accommodation:
                lines.append(f"🏨 **Stay:** {day.accommodation}")
            if day.notes:
                lines.append(f"> {day.notes}")

        lines += [
            "",
            "---",
            "",
            "## 🥗 Food Guide",
        ]
        for tip in pack.food_guide:
            lines.append(f"- {tip}")

        lines += [
            "",
            "## 📝 Check-in Notes",
        ]
        for note in pack.check_in_notes:
            lines.append(f"- {note}")

        ei = pack.emergency_info
        lines += [
            "",
            "---",
            "",
            "## 🆘 Emergency Info",
            f"- **Police:** {ei.police}",
            f"- **Ambulance:** {ei.ambulance}",
            f"- **Fire:** {ei.fire}",
            f"- **Tourist Helpline:** {ei.tourist_helpline}",
        ]
        if ei.hospital:
            lines.append(f"- **Hospital:** {ei.hospital}")
        if ei.notes:
            lines.append(f"- {ei.notes}")

        lines += [
            "",
            "---",
            f"*Generated by SecondBrain Travel Concierge · {pack.generated_at[:10]}*",
        ]
        return "\n".join(lines)


# ── Helpers ───────────────────────────────────────────────────────────────────


def _attr(obj: Any, key: str, default: Any = "") -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _hotel_name(hotel: Any) -> str:
    return str(_attr(hotel, "name", "—"))


def _arrival_str(flight: Any) -> str:
    return str(_attr(flight, "arrival", "?"))


def _date_range(start: str, end: str) -> list[date]:
    """Return list of date objects from start to end inclusive."""
    try:
        s = date.fromisoformat(start[:10])
        e = date.fromisoformat(end[:10])
        days: list[date] = []
        current = s
        while current <= e:
            days.append(current)
            current += timedelta(days=1)
        return days or [s]
    except (ValueError, TypeError):
        return []
