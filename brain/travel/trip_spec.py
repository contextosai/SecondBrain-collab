"""Canonical TripSpec schema and translator for travel intent."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import re
from typing import Any


_BUDGET_RE = re.compile(
    r"(?:₹|inr\s*)\s*([0-9][0-9,]{2,})"
    r"|budget\s*(?:of|around|under)?\s*([0-9][0-9,]{2,})"
    r"|(?:under|below|upto|up to)\s*([0-9][0-9,]{2,})",
    re.IGNORECASE,
)
_PAX_RE = re.compile(
    r"\b([1-9]\d?)\s*(?:adult|adults|traveller|travellers|traveler|travelers|pax|people|persons)\b",
    re.IGNORECASE,
)
_FLEX_DAYS_RE = re.compile(
    r"(?:\+/-|flex(?:ible)?(?:\s+by|\s+of)?)\s*([1-9]\d?)\s*day",
    re.IGNORECASE,
)
_SEAT_RE = re.compile(r"\b(window|aisle)\s+seat\b", re.IGNORECASE)


def _safe_token(value: str) -> str:
    token = re.sub(r"[^a-zA-Z0-9]+", "_", (value or "").strip().lower()).strip("_")
    return token or "unk"


def _parse_budget(query: str, fallback: float) -> float:
    if fallback > 0:
        return float(fallback)
    matches = list(_BUDGET_RE.finditer(query or ""))
    if not matches:
        return 0.0
    value = matches[-1].group(1) or matches[-1].group(2) or matches[-1].group(3) or ""
    value = value.replace(",", "").strip()
    try:
        return float(value)
    except ValueError:
        return 0.0


def _parse_adults(query: str) -> int:
    match = _PAX_RE.search(query or "")
    if not match:
        return 1
    try:
        return max(1, int(match.group(1)))
    except ValueError:
        return 1


def _parse_flex_days(query: str) -> int:
    match = _FLEX_DAYS_RE.search(query or "")
    if not match:
        return 0
    try:
        return min(7, max(0, int(match.group(1))))
    except ValueError:
        return 0


@dataclass(frozen=True)
class TripDates:
    depart: str = ""
    return_date: str = ""
    flex_days: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "depart": self.depart,
            "return": self.return_date,
            "flex_days": self.flex_days,
        }


@dataclass(frozen=True)
class TripPax:
    adults: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {"adults": self.adults}


@dataclass(frozen=True)
class TripBudget:
    currency: str = "INR"
    total: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "currency": self.currency,
            "total": self.total,
        }


@dataclass(frozen=True)
class TravelTripSpec:
    trip_id: str
    origin: str
    destination: str
    dates: TripDates
    pax: TripPax = field(default_factory=TripPax)
    budget: TripBudget = field(default_factory=TripBudget)
    hard: list[str] = field(default_factory=list)
    soft: list[str] = field(default_factory=list)
    preferences: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trip_id": self.trip_id,
            "origin": self.origin,
            "destination": self.destination,
            "dates": self.dates.to_dict(),
            "pax": self.pax.to_dict(),
            "budget": self.budget.to_dict(),
            "hard": list(self.hard),
            "soft": list(self.soft),
            "preferences": dict(self.preferences),
            "metadata": dict(self.metadata),
        }


class TripSpecTranslator:
    """Translate natural language and optional arguments into canonical TripSpec."""

    def translate(
        self,
        *,
        query: str,
        origin: str = "",
        destination: str = "",
        date_start: str = "",
        date_end: str = "",
        budget_amount: float = 0.0,
        min_hotel_stars: int = 0,
        user_preferences: dict[str, Any] | None = None,
    ) -> TravelTripSpec:
        text = str(query or "")
        prefs = dict(user_preferences or {})
        budget = _parse_budget(text, budget_amount)
        hard: list[str] = []
        soft: list[str] = []
        explicit_prefs: dict[str, Any] = {}

        lowered = text.lower()
        if "direct" in lowered and "flight" in lowered:
            explicit_prefs["direct_flights_only"] = True
        if "refundable only" in lowered or "fully refundable" in lowered:
            hard.append("refundable_only")
            explicit_prefs["refundable_only"] = True
        elif "refundable" in lowered:
            hard.append("refundability_preferred")
        if "no 6am" in lowered or "no early" in lowered:
            hard.append("no_early_morning_departure")
        if "quiet" in lowered:
            soft.append("quiet_hotel")
        if "beach" in lowered:
            soft.append("beachfront")

        seat_match = _SEAT_RE.search(text)
        if seat_match:
            explicit_prefs["seat"] = seat_match.group(1).lower()

        min_stars = int(min_hotel_stars or 0)
        if min_stars > 0:
            explicit_prefs["hotel_rating_min"] = float(min_stars)
        elif isinstance(prefs.get("min_hotel_stars"), int) and int(prefs["min_hotel_stars"]) > 0:
            explicit_prefs["hotel_rating_min"] = float(int(prefs["min_hotel_stars"]))

        if prefs.get("seat_class"):
            explicit_prefs.setdefault("seat_class", str(prefs["seat_class"]))
        if prefs.get("direct_flights_only"):
            explicit_prefs.setdefault("direct_flights_only", True)
        if prefs.get("refundable_only"):
            explicit_prefs.setdefault("refundable_only", True)

        dates = TripDates(
            depart=(date_start or "").strip()[:10],
            return_date=(date_end or "").strip()[:10],
            flex_days=_parse_flex_days(text),
        )
        if dates.depart and dates.return_date and dates.return_date < dates.depart:
            dates = TripDates(
                depart=dates.depart, return_date=dates.depart, flex_days=dates.flex_days
            )

        trip_id = f"t_{date.today().isoformat()}_{_safe_token(origin)}_{_safe_token(destination)}"

        return TravelTripSpec(
            trip_id=trip_id,
            origin=str(origin or "").strip(),
            destination=str(destination or "").strip(),
            dates=dates,
            pax=TripPax(adults=_parse_adults(text)),
            budget=TripBudget(currency="INR", total=budget),
            hard=hard,
            soft=soft,
            preferences=explicit_prefs,
            metadata={"source": "TripSpecTranslator"},
        )
