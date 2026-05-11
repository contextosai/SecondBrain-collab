"""Normalization helpers for OTA-grade trip extraction and ranking."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from datetime import timezone as dt_timezone
from typing import Any

from brain.travel.ota.models import (
    BudgetSpec,
    FlexibleDateSpec,
    PreferenceSpec,
    Traveler,
    TripLeg,
    TripSpec,
)

_FROM_TO_RE = re.compile(r"\bfrom\s+([a-zA-Z .()/-]+?)\s+to\s+([a-zA-Z .()/-]+)\b", re.IGNORECASE)
_IATA_TO_RE = re.compile(
    r"\b([a-zA-Z]{3})(?:\s*\([^)]*\))?\s+to\s+([a-zA-Z]{3})(?:\s*\([^)]*\))?\b",
    re.IGNORECASE,
)
_DATE_ISO_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
_DATE_SLASH_RE = re.compile(r"\b(\d{1,2}/\d{1,2}/\d{2,4})\b")
_BUDGET_RE = re.compile(
    r"(?:₹|inr|rs\.?)\s*([0-9][0-9,]{2,})|(?:under|below|budget)\s*([0-9][0-9,]{2,})",
    re.IGNORECASE,
)
_PAX_RE = re.compile(
    r"\b([1-9]\d?)\s*(?:adult|adults|traveller|travellers|traveler|travelers|pax|people)\b",
    re.IGNORECASE,
)
_FLEX_RE = re.compile(r"(?:\+/-|flex(?:ible)?(?:\s+by)?)\s*([1-9]\d?)\s*day", re.IGNORECASE)
_ROUND_TRIP_RE = re.compile(r"\b(round trip|roundtrip|return)\b", re.IGNORECASE)
_MULTI_CITY_RE = re.compile(r"\b(multi city|multicity|open jaw|openjaw)\b", re.IGNORECASE)


def _clean_place(value: str) -> str:
    token = str(value or "").strip()
    token = re.split(
        r"\b(for|with|under|on|after|before|and|tomorrow|today|tonight|next)\b",
        token,
        maxsplit=1,
    )[0]
    token = token.strip(" ,.")
    if not token:
        return ""
    paren_match = re.search(r"\(([^)]+)\)", token)
    if paren_match:
        inner = str(paren_match.group(1)).strip()
        if len(inner) == 3 and inner.isalpha():
            return inner.upper()
    token = re.sub(r"\([^)]*\)", "", token).strip(" ,.")
    if len(token) == 3 and token.isalpha():
        return token.upper()
    return token.title()


def _parse_slash_date(value: str, *, locale: str) -> str | None:
    parts = value.strip().split("/")
    if len(parts) != 3:
        return None
    first, second, year = parts
    try:
        dd = int(first)
        mm = int(second)
        yy = int(year)
    except ValueError:
        return None

    if yy < 100:
        yy += 2000
    month_first = str(locale or "").lower().startswith("en-us")
    if month_first:
        month, day = dd, mm
    else:
        day, month = dd, mm
    try:
        return date(yy, month, day).isoformat()
    except ValueError:
        return None


def parse_budget(text: str) -> float:
    matches = list(_BUDGET_RE.finditer(text or ""))
    if not matches:
        if "cheap" in (text or "").lower() or "budget" in (text or "").lower():
            return 30000.0
        if "luxury" in (text or "").lower():
            return 150000.0
        return 0.0
    raw = matches[-1].group(1) or matches[-1].group(2) or ""
    raw = raw.replace(",", "")
    try:
        return float(raw)
    except ValueError:
        return 0.0


def parse_travelers(text: str) -> list[Traveler]:
    match = _PAX_RE.search(text or "")
    adults = 1
    if match:
        try:
            adults = max(1, int(match.group(1)))
        except ValueError:
            adults = 1
    return [Traveler(traveler_type="adult") for _ in range(adults)]


def parse_flexible_dates(text: str) -> FlexibleDateSpec:
    match = _FLEX_RE.search(text or "")
    flex_days = 0
    if match:
        try:
            flex_days = min(14, max(0, int(match.group(1))))
        except ValueError:
            flex_days = 0
    return FlexibleDateSpec(flexibility_days=flex_days)


def parse_trip_type(text: str) -> str:
    if _MULTI_CITY_RE.search(text or ""):
        lowered = (text or "").lower()
        if "open jaw" in lowered or "openjaw" in lowered:
            return "openjaw"
        return "multicity"
    if _ROUND_TRIP_RE.search(text or ""):
        return "roundtrip"
    return "oneway"


def parse_dates(text: str, *, locale: str = "en-IN") -> tuple[str, str]:
    iso_matches = _DATE_ISO_RE.findall(text or "")
    slash_matches = _DATE_SLASH_RE.findall(text or "")
    parsed: list[str] = []
    parsed.extend([value for value in iso_matches if value])
    for raw in slash_matches:
        parsed_value = _parse_slash_date(raw, locale=locale)
        if parsed_value:
            parsed.append(parsed_value)
    if not parsed:
        return "", ""
    parsed = sorted(set(parsed))
    if len(parsed) == 1:
        return parsed[0], ""
    return parsed[0], parsed[1]


def parse_route(text: str, *, origin_hint: str = "", destination_hint: str = "") -> tuple[str, str]:
    origin = _clean_place(origin_hint)
    destination = _clean_place(destination_hint)
    if origin and destination:
        return origin, destination
    match = _FROM_TO_RE.search(text or "")
    if not match:
        compact = _IATA_TO_RE.search(text or "")
        if not compact:
            return origin, destination
        parsed_origin = _clean_place(compact.group(1))
        parsed_destination = _clean_place(compact.group(2))
        return parsed_origin or origin, parsed_destination or destination
    parsed_origin = _clean_place(match.group(1))
    parsed_destination = _clean_place(match.group(2))
    return parsed_origin or origin, parsed_destination or destination


def infer_preference_profile(text: str) -> PreferenceSpec:
    lowered = (text or "").lower()
    pref = PreferenceSpec()
    if "veg" in lowered or "vegetarian" in lowered:
        pref.veg_friendly = True
    if "refundable" in lowered:
        pref.refundable_preferred = True
    if "window seat" in lowered:
        pref.seat_preference = "window"
    elif "aisle seat" in lowered:
        pref.seat_preference = "aisle"
    if "extra baggage" in lowered or "check-in baggage" in lowered:
        pref.baggage_preference = "extra"
    if "cheap" in lowered or "budget" in lowered:
        pref.hotel_stars_min = 3
    if "luxury" in lowered:
        pref.hotel_stars_min = 5
    for airline in ("indigo", "air india", "vistara", "spicejet", "akasa"):
        if airline in lowered:
            pref.preferred_airlines.append(airline.title())
    return pref


def parse_trip_spec(
    text: str,
    *,
    locale: str = "en-IN",
    timezone: str = "Asia/Kolkata",
    origin_hint: str = "",
    destination_hint: str = "",
    defaults: dict[str, Any] | None = None,
) -> TripSpec:
    origin, destination = parse_route(
        text, origin_hint=origin_hint, destination_hint=destination_hint
    )
    depart, return_date = parse_dates(text, locale=locale)
    budget = parse_budget(text)
    travelers = parse_travelers(text)
    pref = infer_preference_profile(text)
    flex = parse_flexible_dates(text)

    if not depart and "weekend" in (text or "").lower():
        today = date.today()
        days_until_saturday = (5 - today.weekday()) % 7
        saturday = today + timedelta(days=days_until_saturday)
        depart = saturday.isoformat()
        return_date = (saturday + timedelta(days=2)).isoformat()

    leg = TripLeg(origin=origin, destination=destination, date=depart)
    trip = TripSpec(
        travelers=travelers,
        trip_type=parse_trip_type(text),
        legs=[leg] if origin or destination or depart else [],
        flexible_dates=FlexibleDateSpec(
            start_date=depart,
            end_date=return_date,
            flexibility_days=flex.flexibility_days,
        ),
        budget=BudgetSpec(currency="INR", hard_cap=budget, preferred=budget),
        preferences=pref,
        locale=locale,
        timezone=timezone,
        metadata={
            "parsed_at": datetime.now(dt_timezone.utc).isoformat(),
            "source": "ota_normalizer",
        },
    )

    for key, value in (defaults or {}).items():
        if key == "payment_preferences" and isinstance(value, list):
            trip.payment_preferences = [str(item) for item in value]
        if key == "corporate_mode" and isinstance(value, dict):
            trip.corporate_mode.enabled = bool(value.get("enabled", False))
            trip.corporate_mode.gst_invoice_required = bool(
                value.get("gst_invoice_required", False)
            )
    return trip


def summarize_budget_label(text: str) -> str:
    lowered = (text or "").lower()
    if "luxury" in lowered:
        return "luxury"
    if "cheap" in lowered or "budget" in lowered:
        return "budget"
    return "balanced"


def rank_offers(offers: list[dict[str, Any]], *, max_items: int = 5) -> list[dict[str, Any]]:
    sorted_offers = sorted(
        offers,
        key=lambda item: (
            -float(item.get("score", 0.0)),
            float(item.get("total_price", item.get("price", 0.0))),
            str(item.get("offer_id", "")),
        ),
    )
    return sorted_offers[: max(3, min(7, max_items))]
