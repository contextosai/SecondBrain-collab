"""Unified hotel and flight scoring utilities for the travel module.

Replaces the 3 independent scoring blocks that existed in:
- assistant.py::_answer_hotels (0.6 value / 0.4 budget)
- assistant.py::_answer_flights (0.55 price / 0.35 comfort / 0.1 refund)
- planner.py::TravelPlanScorer (full multi-objective, stays for plan-level)

Gap 2 — Traveler profile amenity filters:
  family   → pool, kids_club, family_room
  business → wifi, business_center, late_checkout
  luxury   → spa, concierge, butler
  solo     → safe, 24h_front_desk
"""

from __future__ import annotations

from typing import Any

# ── Amenity preference maps ──────────────────────────────────────────

_PROFILE_AMENITIES: dict[str, frozenset[str]] = {
    "family": frozenset(
        {
            "pool",
            "swimming_pool",
            "kids_club",
            "kids_pool",
            "family_room",
            "playground",
            "children",
            "family",
        }
    ),
    "business": frozenset(
        {
            "wifi",
            "free_wifi",
            "business_center",
            "business center",
            "late_checkout",
            "early_checkin",
            "conference",
            "airport_shuttle",
        }
    ),
    "luxury": frozenset(
        {
            "spa",
            "concierge",
            "butler",
            "valet",
            "infinity_pool",
            "rooftop",
            "fine_dining",
            "minibar",
            "jacuzzi",
        }
    ),
    "solo": frozenset(
        {"safe", "24h_front_desk", "24_hour", "lockers", "solo_friendly", "security", "female_only"}
    ),
    "budget": frozenset(),  # budget profile relies on price score, not amenities
}


def _amenity_bonus(amenities: Any, traveler_profile: str) -> float:
    """Return a 0.0–0.15 bonus based on profile-amenity alignment.

    *amenities* may be a list, set, or frozenset of strings (case-insensitive).
    Returns 0.0 for unknown profiles or empty amenity lists.
    """
    profile = str(traveler_profile or "").lower().strip()
    desired = _PROFILE_AMENITIES.get(profile)
    if not desired:
        return 0.0
    if not amenities:
        return 0.0

    amenity_set = {str(a).lower().replace(" ", "_") for a in amenities}
    # Also check original tokens for partial matches (e.g. "swimming pool" → "swimming_pool")
    amenity_words = {str(a).lower() for a in amenities}

    matched = 0
    for want in desired:
        want_norm = want.replace("_", " ")
        if want in amenity_set or want_norm in amenity_words:
            matched += 1

    # Bonus scales 0 → 0.15 (capped at 3 matches)
    return min(0.15, matched * 0.05)


# ── Hotel scorer ─────────────────────────────────────────────────────


def score_hotel(
    hotel: Any,
    *,
    budget: float = 0.0,
    traveler_profile: str = "",
    min_stars: int = 0,
) -> float:
    """Return a 0–1 overall score for a hotel candidate.

    Weights:
      60% star quality (+ refundable bonus)
      30% budget proximity
      10% amenity profile match

    Args:
        hotel: Any object with .stars, .total_price, .refundable, .amenities
        budget: Total budget cap (0 = unconstrained)
        traveler_profile: 'family'|'business'|'luxury'|'solo'|'budget'|''
        min_stars: Filter minimum (used by callers, not scoring)
    """
    stars: int = int(getattr(hotel, "stars", 0) or 0)
    total_price: float = float(getattr(hotel, "total_price", 0) or 0)
    refundable: bool = bool(getattr(hotel, "refundable", False))
    amenities: Any = getattr(hotel, "amenities", [])

    # Quality: star rating 0–5 → 0–1, with +0.1 refundable bonus
    value_score = min(1.0, (stars / 5.0) + (0.1 if refundable else 0.0))

    # Budget: 0 = unconstrained → neutral 0.6
    if budget > 0:
        budget_score = max(0.0, 1.0 - (total_price / max(budget, 1.0)))
    else:
        budget_score = 0.6

    amenity_score = _amenity_bonus(amenities, traveler_profile)

    overall = (0.60 * value_score) + (0.30 * budget_score) + amenity_score
    return round(min(1.0, overall), 4)


def hotel_row(
    hotel: Any,
    *,
    budget: float = 0.0,
    traveler_profile: str = "",
) -> dict[str, Any]:
    """Build the output dict for a hotel recommendation row."""
    amenity_bonus = _amenity_bonus(getattr(hotel, "amenities", []), traveler_profile)
    overall = score_hotel(hotel, budget=budget, traveler_profile=traveler_profile)
    source = getattr(hotel, "source", "mock")
    return {
        "hotel_id": getattr(hotel, "hotel_id", ""),
        "hotel_name": getattr(hotel, "name", ""),
        "location": getattr(hotel, "location", ""),
        "stars": getattr(hotel, "stars", 0),
        "currency": getattr(hotel, "currency", "INR"),
        "total_price": getattr(hotel, "total_price", 0),
        "price_per_night": getattr(hotel, "price_per_night", 0),
        "refundable": bool(getattr(hotel, "refundable", False)),
        "amenities": list(getattr(hotel, "amenities", [])),
        "source": source,
        "overall_score": overall,
        "amenity_profile_bonus": round(amenity_bonus, 4),
        "rationale": (
            f"{getattr(hotel, 'stars', 0)}★ with "
            f"{'refundable' if getattr(hotel, 'refundable', False) else 'non-refundable'} "
            f"booking at {getattr(hotel, 'currency', 'INR')} "
            f"{float(getattr(hotel, 'total_price', 0)):.0f} total."
        ),
    }


# ── Flight scorer ────────────────────────────────────────────────────


def score_flight(
    flight: Any,
    *,
    max_price: float = 1.0,
    budget: float = 0.0,
    direct_flights_only: bool = False,
    refundable_only: bool = False,
) -> float:
    """Return a 0–1 overall score for a flight candidate.

    Weights:
      55% price (lower is better)
      35% comfort (direct = 1.0, with stops = 0.6)
      10% refundable bonus

    Args:
        flight: Any object with .price, .stops, .refundable
        max_price: Max price across all candidates for normalization
        budget: Budget cap for filtering check (0 = unconstrained)
        direct_flights_only: Caller-side filter; scoring reflects reality
        refundable_only: Caller-side filter; scoring reflects reality
    """
    price: float = float(getattr(flight, "price", 0) or 0)
    stops: int = int(getattr(flight, "stops", 0) or 0)
    refundable: bool = bool(getattr(flight, "refundable", False))

    price_score = max(0.0, 1.0 - (price / max(max_price, 1.0)))
    comfort_score = 1.0 if stops == 0 else max(0.0, 1.0 - stops * 0.2)
    refund_bonus = 0.1 if refundable else 0.0

    overall = (0.55 * price_score) + (0.35 * comfort_score) + refund_bonus
    return round(min(1.0, overall), 4)


def flight_row(
    flight: Any,
    *,
    max_price: float = 1.0,
) -> dict[str, Any]:
    """Build the output dict for a flight recommendation row."""
    overall = score_flight(flight, max_price=max_price)
    return {
        "flight_id": getattr(flight, "flight_id", ""),
        "airline": getattr(flight, "airline", ""),
        "origin": getattr(flight, "origin", ""),
        "destination": getattr(flight, "destination", ""),
        "departure": getattr(flight, "departure", ""),
        "arrival": getattr(flight, "arrival", ""),
        "duration_minutes": getattr(flight, "duration_minutes", 0),
        "stops": getattr(flight, "stops", 0),
        "seat_class": getattr(flight, "seat_class", "economy"),
        "price": getattr(flight, "price", 0),
        "currency": getattr(flight, "currency", "INR"),
        "refundable": bool(getattr(flight, "refundable", False)),
        "overall_score": overall,
        "rationale": (
            f"{getattr(flight, 'airline', '')} with {getattr(flight, 'stops', 0)} stop(s), "
            f"{getattr(flight, 'currency', 'INR')} {float(getattr(flight, 'price', 0)):.0f}, "
            f"{getattr(flight, 'duration_minutes', 0)} minutes."
        ),
    }
