"""Trip Policy Checker — commonsense validation of a trip plan.

Rules checked
-------------
budget_fit          Total estimated cost must not exceed budget (with 10% slack).
hotel_early_arrival Flight arrives before standard check-in (14:00) → flag.
hotel_late_checkout Return flight departs before standard checkout (12:00) → flag.
arrive_by           Flight arrival time must respect the user's arrive_by constraint.
low_hassle          Direct-flight requested but best option has stops → warn.
dietary_reminder    Non-default dietary preference noted in trip pack food guide.
min_hotel_stars     Best hotel must meet the minimum star rating.
"""

from __future__ import annotations

import logging
from typing import Any

from .schemas import ConciergePreferences, PolicyViolation

logger = logging.getLogger(__name__)

# Standard hotel timings
_CHECKIN_HOUR = 14  # 14:00
_CHECKOUT_HOUR = 12  # 12:00

# Destinations known to be vegetarian-friendly (lower-cased)
_VEG_FRIENDLY: frozenset[str] = frozenset(
    {
        "dharamshala",
        "mcleod ganj",
        "rishikesh",
        "haridwar",
        "varanasi",
        "vrindavan",
        "mathura",
        "tirupati",
        "shirdi",
        "puri",
        "amritsar",
        "pushkar",
        "mount abu",
    }
)


class TripPolicyChecker:
    """Validates a trip plan against commonsense timing and preference rules."""

    def validate(
        self,
        flights: list[Any],
        hotels: list[Any],
        preferences: ConciergePreferences,
        budget: float,
        destination: str = "",
    ) -> list[PolicyViolation]:
        """Run all checks; return list of PolicyViolation (may be empty)."""
        violations: list[PolicyViolation] = []
        violations.extend(self._check_budget(flights, hotels, budget))
        violations.extend(self._check_hotel_timing(flights, hotels))
        violations.extend(self._check_arrive_by(flights, preferences))
        violations.extend(self._check_low_hassle(flights, preferences))
        violations.extend(self._check_min_stars(hotels, preferences))
        violations.extend(self._check_dietary(preferences, destination))
        return violations

    # ── Individual rule checks ────────────────────────────────────────────────

    def _check_budget(
        self, flights: list[Any], hotels: list[Any], budget: float
    ) -> list[PolicyViolation]:
        if not flights or not hotels or budget <= 0:
            return []
        flight_price = _price(flights[0])
        hotel_price = _total_price(hotels[0])
        total = flight_price + hotel_price
        if total > budget * 1.10:
            over = total - budget
            return [
                PolicyViolation(
                    rule="budget_exceeded",
                    description=(
                        f"Best option ₹{total:,.0f} exceeds budget ₹{budget:,.0f} by ₹{over:,.0f}"
                    ),
                    severity="warning",
                    suggestion=(
                        "Consider relaxing hotel star rating, travel dates, or "
                        "increasing budget by ₹{:,.0f}".format(over)
                    ),
                )
            ]
        return []

    def _check_hotel_timing(self, flights: list[Any], hotels: list[Any]) -> list[PolicyViolation]:
        violations: list[PolicyViolation] = []
        if not flights:
            return violations

        # Outbound: arrival before standard check-in
        arrival_hour = _arrival_hour(flights[0])
        if arrival_hour is not None and arrival_hour < _CHECKIN_HOUR:
            violations.append(
                PolicyViolation(
                    rule="early_arrival_before_checkin",
                    description=(
                        f"Flight arrives at {arrival_hour:02d}:xx but standard "
                        f"hotel check-in is {_CHECKIN_HOUR:02d}:00"
                    ),
                    severity="warning",
                    suggestion=(
                        "Request early check-in or arrange luggage storage. "
                        "Most hotels hold luggage free of charge."
                    ),
                )
            )

        # Return: departure before standard check-out
        if len(flights) > 1:
            dep_hour = _departure_hour(flights[-1])
            if dep_hour is not None and dep_hour < _CHECKOUT_HOUR:
                violations.append(
                    PolicyViolation(
                        rule="late_checkout_required",
                        description=(
                            f"Return flight departs at {dep_hour:02d}:xx but standard "
                            f"checkout is {_CHECKOUT_HOUR:02d}:00"
                        ),
                        severity="warning",
                        suggestion=(
                            "Arrange late checkout (extra charge likely) or store "
                            "luggage at hotel after checkout."
                        ),
                    )
                )

        return violations

    def _check_arrive_by(
        self, flights: list[Any], preferences: ConciergePreferences
    ) -> list[PolicyViolation]:
        if not preferences.arrive_by or not flights:
            return []
        limit_h, limit_m = _parse_hhmm(preferences.arrive_by)
        arrival_hour = _arrival_hour(flights[0])
        arrival_min = _arrival_minute(flights[0])
        if arrival_hour is None:
            return []
        total_arrival = arrival_hour * 60 + (arrival_min or 0)
        total_limit = limit_h * 60 + limit_m
        if total_arrival > total_limit:
            return [
                PolicyViolation(
                    rule="arrive_by_violated",
                    description=(
                        f"Flight arrives at {arrival_hour:02d}:{arrival_min or 0:02d} "
                        f"which is after your arrive-by constraint of {preferences.arrive_by}"
                    ),
                    severity="warning",
                    suggestion=("Look for an earlier flight or adjust your arrive-by time."),
                )
            ]
        return []

    def _check_low_hassle(
        self, flights: list[Any], preferences: ConciergePreferences
    ) -> list[PolicyViolation]:
        if not preferences.low_hassle or not flights:
            return []
        stops = getattr(flights[0], "stops", None)
        if stops is None:
            stops = int(flights[0].get("stops", 0)) if isinstance(flights[0], dict) else 0
        if stops > 0:
            return [
                PolicyViolation(
                    rule="low_hassle_connecting_flight",
                    description=(f"Best flight has {stops} stop(s) but low-hassle mode is on"),
                    severity="warning",
                    suggestion=(
                        "Filter for direct flights only; cost may increase. "
                        "Add --direct-only flag or set preferences.low_hassle=True."
                    ),
                )
            ]
        return []

    def _check_min_stars(
        self, hotels: list[Any], preferences: ConciergePreferences
    ) -> list[PolicyViolation]:
        if not hotels or preferences.min_hotel_stars <= 0:
            return []
        stars = getattr(hotels[0], "stars", None)
        if stars is None:
            stars = int(hotels[0].get("stars", 0)) if isinstance(hotels[0], dict) else 0
        if stars < preferences.min_hotel_stars:
            return [
                PolicyViolation(
                    rule="hotel_stars_below_minimum",
                    description=(
                        f"Best hotel is {stars}-star but you prefer "
                        f"≥{preferences.min_hotel_stars}-star"
                    ),
                    severity="warning",
                    suggestion="Increase budget or relax star-rating requirement.",
                )
            ]
        return []

    def _check_dietary(
        self, preferences: ConciergePreferences, destination: str
    ) -> list[PolicyViolation]:
        if preferences.dietary in ("any", "non_veg"):
            return []
        dest_lower = destination.lower()
        is_veg_friendly = any(d in dest_lower for d in _VEG_FRIENDLY)
        if is_veg_friendly:
            return [
                PolicyViolation(
                    rule="dietary_note",
                    description=(
                        f"{destination} is well-known for {preferences.dietary}-friendly options"
                    ),
                    severity="info",
                    suggestion=("Food guide in your Trip Pack highlights the best options."),
                )
            ]
        return [
            PolicyViolation(
                rule="dietary_reminder",
                description=(
                    f"Dietary preference '{preferences.dietary}' noted — verify "
                    f"food options in {destination or 'destination'} before travel"
                ),
                severity="info",
                suggestion=(
                    "Trip Pack food guide includes verified veg/dietary options. "
                    "When in doubt, search 'veg restaurants near [hotel name]'."
                ),
            )
        ]


# ── Parsing helpers ───────────────────────────────────────────────────────────


def _price(flight: Any) -> float:
    if isinstance(flight, dict):
        return float(flight.get("price", 0))
    return float(getattr(flight, "price", 0))


def _total_price(hotel: Any) -> float:
    if isinstance(hotel, dict):
        return float(hotel.get("total_price", 0))
    return float(getattr(hotel, "total_price", 0))


def _arrival_hour(flight: Any) -> int | None:
    arrival = (
        flight.get("arrival") if isinstance(flight, dict) else getattr(flight, "arrival", None)
    )
    return _hour_from_dt(arrival)


def _arrival_minute(flight: Any) -> int | None:
    arrival = (
        flight.get("arrival") if isinstance(flight, dict) else getattr(flight, "arrival", None)
    )
    return _minute_from_dt(arrival)


def _departure_hour(flight: Any) -> int | None:
    dep = (
        flight.get("departure") if isinstance(flight, dict) else getattr(flight, "departure", None)
    )
    return _hour_from_dt(dep)


def _hour_from_dt(dt_str: str | None) -> int | None:
    if not dt_str:
        return None
    try:
        # Handles "2026-12-20T08:30", "2026-12-20 08:30", "08:30"
        time_part = dt_str.split("T")[-1] if "T" in dt_str else dt_str.split(" ")[-1]
        return int(time_part[:2])
    except (ValueError, IndexError):
        return None


def _minute_from_dt(dt_str: str | None) -> int | None:
    if not dt_str:
        return None
    try:
        time_part = dt_str.split("T")[-1] if "T" in dt_str else dt_str.split(" ")[-1]
        parts = time_part[:5].split(":")
        return int(parts[1]) if len(parts) > 1 else 0
    except (ValueError, IndexError):
        return None


def _parse_hhmm(s: str) -> tuple[int, int]:
    """Parse '22:00', '10pm', '10:00 pm' → (hour, minute)."""
    s = s.strip().lower()
    pm = "pm" in s
    am = "am" in s
    s = s.replace("pm", "").replace("am", "").strip()
    if ":" in s:
        h, m = int(s.split(":")[0]), int(s.split(":")[1])
    else:
        h, m = int(s), 0
    if pm and h < 12:
        h += 12
    if am and h == 12:
        h = 0
    return h, m
