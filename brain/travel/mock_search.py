"""Simulated flight and hotel search engines for the travel system."""

from __future__ import annotations

import hashlib
from typing import Any
from uuid import uuid4

from brain.travel.models import FlightSearchResult, HotelSearchResult


def _deterministic_seed(key: str) -> int:
    """Create a deterministic seed from a string key."""
    return int(hashlib.md5(key.encode()).hexdigest()[:8], 16)


def _seeded_variance(seed: int, base: float, variance_pct: float = 0.3) -> float:
    """Generate deterministic price variance from seed."""
    factor = 1.0 + (((seed % 100) / 100.0) - 0.5) * 2 * variance_pct
    return round(base * factor, 2)


_AIRLINES = [
    {"name": "IndiGo", "code": "6E", "price_factor": 1.0, "refundable": False},
    {"name": "Air India", "code": "AI", "price_factor": 1.15, "refundable": True},
    {"name": "Akasa Air", "code": "QP", "price_factor": 0.92, "refundable": False},
    {"name": "SpiceJet", "code": "SG", "price_factor": 0.9, "refundable": False},
    {"name": "Air India Express", "code": "IX", "price_factor": 0.88, "refundable": False},
]

_HOTEL_TIERS = [
    {
        "tier": "budget",
        "stars": 2,
        "price_factor": 0.3,
        "brands": ["OYO", "FabHotel", "Ginger", "Treebo"],
    },
    {
        "tier": "economy",
        "stars": 2,
        "price_factor": 0.5,
        "brands": ["Ibis", "Lemon Tree Premier", "Keys Select", "Citrus"],
    },
    {
        "tier": "standard",
        "stars": 3,
        "price_factor": 0.7,
        "brands": ["Novotel", "Holiday Inn", "Courtyard Marriott", "Four Points"],
    },
    {
        "tier": "comfort",
        "stars": 3,
        "price_factor": 1.0,
        "brands": ["Hyatt Place", "Aloft", "Hilton Garden Inn", "Radisson Blu"],
    },
    {
        "tier": "superior",
        "stars": 4,
        "price_factor": 1.3,
        "brands": ["Sheraton", "Westin", "DoubleTree", "Pullman"],
    },
    {
        "tier": "premium",
        "stars": 4,
        "price_factor": 1.6,
        "brands": ["Marriott", "Hilton", "InterContinental", "Hyatt Regency"],
    },
    {
        "tier": "luxury",
        "stars": 5,
        "price_factor": 2.0,
        "brands": ["JW Marriott", "The Leela", "Taj", "ITC Grand"],
    },
    {
        "tier": "ultra_luxury",
        "stars": 5,
        "price_factor": 3.0,
        "brands": ["Ritz-Carlton", "Four Seasons", "Park Hyatt", "Oberoi"],
    },
]


class MockFlightSearch:
    """Simulated flight search engine with deterministic results."""

    def search(
        self,
        origin: str,
        dest: str,
        date: str,
        seat_class: str = "economy",
    ) -> list[FlightSearchResult]:
        key = f"{origin}:{dest}:{date}"
        base_seed = _deterministic_seed(key)
        base_price = 3000 + (base_seed % 5000)

        class_multiplier = {
            "economy": 1.0,
            "premium_economy": 1.5,
            "business": 2.5,
            "first": 4.0,
        }.get(seat_class, 1.0)

        results = []
        for i, airline in enumerate(_AIRLINES):
            flight_seed = base_seed + i * 137
            price = _seeded_variance(
                flight_seed,
                base_price * airline["price_factor"] * class_multiplier,
                variance_pct=0.2,
            )
            duration_base = 60 + (base_seed % 180)
            stops = 0 if (flight_seed % 4) < 3 else 1  # 75% direct
            duration = duration_base + (stops * 45)

            dep_hour = 6 + (flight_seed % 14)
            dep_min = (flight_seed % 4) * 15
            arr_hour = dep_hour + (duration // 60)
            arr_min = (dep_min + duration) % 60

            results.append(
                FlightSearchResult(
                    flight_id=f"fl_{uuid4().hex[:12]}",
                    airline=airline["name"],
                    origin=origin,
                    destination=dest,
                    departure=f"{date}T{dep_hour:02d}:{dep_min:02d}",
                    arrival=f"{date}T{arr_hour:02d}:{arr_min:02d}",
                    duration_minutes=duration,
                    stops=stops,
                    seat_class=seat_class,
                    price=price,
                    currency="INR",
                    refundable=airline["refundable"],
                )
            )

        return sorted(results, key=lambda r: r.price)

    def search_from_route(
        self,
        route_metadata: dict[str, Any],
        date: str,
        seat_class: str = "economy",
    ) -> list[FlightSearchResult]:
        """Generate flights from KG route metadata."""
        airlines = route_metadata.get("airlines", ["IndiGo"])
        base_duration = route_metadata.get("duration_min", 120)
        base_price = route_metadata.get("base_price", 4000)
        origin = route_metadata.get("from", "")
        dest = route_metadata.get("to", "")

        key = f"{origin}:{dest}:{date}"
        base_seed = _deterministic_seed(key)

        class_multiplier = {
            "economy": 1.0,
            "premium_economy": 1.5,
            "business": 2.5,
            "first": 4.0,
        }.get(seat_class, 1.0)

        results = []
        for i, airline_name in enumerate(airlines):
            flight_seed = base_seed + i * 137
            airline_info = next((a for a in _AIRLINES if a["name"] == airline_name), _AIRLINES[0])
            price = _seeded_variance(
                flight_seed,
                base_price * airline_info["price_factor"] * class_multiplier,
                variance_pct=0.2,
            )
            stops = 0 if (flight_seed % 4) < 3 else 1
            duration = base_duration + (stops * 45)

            dep_hour = 6 + (flight_seed % 14)
            dep_min = (flight_seed % 4) * 15
            arr_hour = dep_hour + (duration // 60)
            arr_min = (dep_min + duration) % 60

            results.append(
                FlightSearchResult(
                    flight_id=f"fl_{uuid4().hex[:12]}",
                    airline=airline_name,
                    origin=origin,
                    destination=dest,
                    departure=f"{date}T{dep_hour:02d}:{dep_min:02d}",
                    arrival=f"{date}T{arr_hour:02d}:{arr_min:02d}",
                    duration_minutes=duration,
                    stops=stops,
                    seat_class=seat_class,
                    price=price,
                    currency="INR",
                    refundable=airline_info.get("refundable", False),
                )
            )

        return sorted(results, key=lambda r: r.price)


class MockHotelSearch:
    """Simulated hotel search engine with deterministic results."""

    def search(
        self,
        location: str,
        check_in: str,
        check_out: str,
    ) -> list[HotelSearchResult]:
        key = f"{location}:{check_in}:{check_out}"
        base_seed = _deterministic_seed(key)
        base_price_per_night = 3000 + (base_seed % 4000)

        # Calculate nights
        nights = self._calc_nights(check_in, check_out)
        if nights <= 0:
            nights = 1

        results = []
        for i, tier in enumerate(_HOTEL_TIERS):
            hotel_seed = base_seed + i * 251
            price_per_night = _seeded_variance(
                hotel_seed,
                base_price_per_night * tier["price_factor"],
                variance_pct=0.15,
            )
            total = round(price_per_night * nights, 2)

            amenities_pool = ["wifi", "ac", "restaurant", "pool", "spa", "gym", "bar", "parking"]
            num_amenities = min(tier["stars"] + 1, len(amenities_pool))
            amenities = amenities_pool[:num_amenities]

            brands = tier.get("brands", [tier["tier"].title()])
            brand = brands[hotel_seed % len(brands)]
            results.append(
                HotelSearchResult(
                    hotel_id=f"htl_{uuid4().hex[:12]}",
                    name=f"{brand} [sim]",
                    location=location,
                    stars=tier["stars"],
                    check_in=check_in,
                    check_out=check_out,
                    price_per_night=price_per_night,
                    total_price=total,
                    currency="INR",
                    amenities=amenities,
                    refundable=tier["stars"] >= 4,
                    source="mock",
                )
            )

        return sorted(results, key=lambda r: r.total_price)

    @staticmethod
    def _calc_nights(check_in: str, check_out: str) -> int:
        try:
            from datetime import date as dt_date

            ci = dt_date.fromisoformat(check_in[:10])
            co = dt_date.fromisoformat(check_out[:10])
            return (co - ci).days
        except (ValueError, TypeError):
            return 1
