"""Road corridor midpoint advisor for stopover hotel recommendations."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from brain.travel.mock_search import MockHotelSearch

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CorridorStop:
    city: str
    hours_from_a: float
    hours_from_b: float


@dataclass(frozen=True)
class RoadCorridor:
    name: str
    endpoint_a: set[str]
    endpoint_b: set[str]
    stops: tuple[CorridorStop, ...]


def _normalize_place(value: str) -> str:
    token = " ".join(str(value or "").strip().lower().replace("-", " ").split())
    aliases = {
        "gurgaon": "gurugram",
        "new delhi": "delhi",
        "mcleod ganj": "mcleodganj",
    }
    return aliases.get(token, token)


def _safe_dates(check_in: str, check_out: str) -> tuple[str, str]:
    fallback_start = date.today()
    try:
        start = date.fromisoformat((check_in or "").strip()[:10])
    except ValueError:
        start = fallback_start

    try:
        end = date.fromisoformat((check_out or "").strip()[:10])
    except ValueError:
        end = start + timedelta(days=1)

    if end <= start:
        end = start + timedelta(days=1)
    return start.isoformat(), end.isoformat()


_CORRIDORS: tuple[RoadCorridor, ...] = (
    RoadCorridor(
        name="Gurugram/Delhi <-> Dharamshala",
        endpoint_a={"gurugram", "delhi"},
        endpoint_b={"dharamshala", "mcleodganj"},
        stops=(
            CorridorStop(city="Chandigarh", hours_from_a=4.7, hours_from_b=5.0),
            CorridorStop(city="Ludhiana", hours_from_a=5.2, hours_from_b=4.5),
            CorridorStop(city="Anandpur Sahib", hours_from_a=5.8, hours_from_b=3.8),
            CorridorStop(city="Una", hours_from_a=6.6, hours_from_b=2.9),
        ),
    ),
    RoadCorridor(
        name="Delhi <-> Manali",
        endpoint_a={"delhi", "gurugram"},
        endpoint_b={"manali"},
        stops=(
            CorridorStop(city="Chandigarh", hours_from_a=4.8, hours_from_b=6.6),
            CorridorStop(city="Mandi", hours_from_a=8.6, hours_from_b=2.6),
            CorridorStop(city="Bilaspur", hours_from_a=7.1, hours_from_b=4.2),
        ),
    ),
)


class TravelRouteAdvisor:
    """Recommend midpoint stopover stays for known road corridors."""

    def __init__(self, *, hotel_search: MockHotelSearch | None = None, use_mcp: bool = True):
        self.hotel_search = hotel_search or MockHotelSearch()
        self._mcp_client: Any | None = None
        if use_mcp:
            try:
                from brain.travel.hotels_mcp import HotelsMCPClient

                self._mcp_client = HotelsMCPClient.from_config()
            except Exception as exc:
                logger.debug("route_advisor: hotels MCP unavailable, using mock (%s)", exc)

    def _search_hotels(self, city: str, check_in: str, check_out: str) -> list[Any]:
        """Search hotels via MCP with fallback to mock search."""
        if self._mcp_client is not None:
            try:
                if self._mcp_client.is_available():
                    from brain.travel.hotels_mcp import HotelsMCPClient

                    result = self._mcp_client.search_hotels(
                        city=city,
                        rephrased_query=f"hotels in {city}",
                        check_in=check_in,
                        check_out=check_out,
                    )
                    hotels = HotelsMCPClient.parse_search_response(
                        result, city=city, check_in=check_in, check_out=check_out
                    )
                    if hotels:
                        return hotels
                    logger.debug(
                        "route_advisor: hotels MCP returned 0 results for %s, using mock", city
                    )
            except Exception as exc:
                logger.warning("route_advisor: hotels MCP error for %s: %s", city, exc)
        return self.hotel_search.search(city, check_in, check_out)

    def recommend_midway_stays(
        self,
        *,
        origin: str,
        destination: str,
        date_start: str = "",
        date_end: str = "",
        budget_amount: float = 0.0,
        min_hotel_stars: int = 0,
        max_results: int = 5,
    ) -> dict[str, Any]:
        normalized_origin = _normalize_place(origin)
        normalized_destination = _normalize_place(destination)
        corridor, reversed_direction = self._match_corridor(
            normalized_origin, normalized_destination
        )
        if corridor is None:
            return {
                "corridor": None,
                "supported_corridors": [c.name for c in _CORRIDORS],
                "options": [],
                "message": "No known road corridor match for midpoint recommendation.",
            }

        check_in, check_out = _safe_dates(date_start, date_end)
        options: list[dict[str, Any]] = []
        for stop in corridor.stops:
            hours_from_origin = stop.hours_from_b if reversed_direction else stop.hours_from_a
            hours_to_destination = stop.hours_from_a if reversed_direction else stop.hours_from_b
            total_hours = max(0.1, hours_from_origin + hours_to_destination)
            midpoint_target = total_hours / 2.0
            midpoint_score = max(
                0.0, 1.0 - abs(hours_from_origin - midpoint_target) / midpoint_target
            )

            hotels = self._search_hotels(stop.city, check_in, check_out)
            for hotel in hotels:
                if min_hotel_stars > 0 and hotel.stars < min_hotel_stars:
                    continue
                if budget_amount > 0 and hotel.total_price > budget_amount:
                    continue
                options.append(
                    self._to_option(
                        stop_city=stop.city,
                        hours_from_origin=hours_from_origin,
                        hours_to_destination=hours_to_destination,
                        midpoint_score=midpoint_score,
                        hotel=hotel,
                        budget_amount=budget_amount,
                    )
                )

        options.sort(key=lambda item: item["overall_score"], reverse=True)
        deduped: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in options:
            key = f"{row['stop_city']}::{row['hotel_name']}"
            if key in seen:
                continue
            seen.add(key)
            deduped.append(row)
            if len(deduped) >= max(1, int(max_results)):
                break

        return {
            "corridor": corridor.name,
            "check_in": check_in,
            "check_out": check_out,
            "options": deduped,
            "message": "ok" if deduped else "No midpoint stay options found after filtering.",
        }

    @staticmethod
    def _to_option(
        *,
        stop_city: str,
        hours_from_origin: float,
        hours_to_destination: float,
        midpoint_score: float,
        hotel: Any,
        budget_amount: float,
    ) -> dict[str, Any]:
        value_score = min(1.0, (hotel.stars / 5.0) + (0.1 if hotel.refundable else 0.0))
        if budget_amount > 0:
            cost_score = max(0.0, 1.0 - (hotel.total_price / max(budget_amount, 1.0)))
        else:
            cost_score = 0.6

        overall_score = (0.5 * midpoint_score) + (0.3 * value_score) + (0.2 * cost_score)
        rationale = (
            f"{stop_city} splits the drive into ~{hours_from_origin:.1f}h + {hours_to_destination:.1f}h; "  # noqa: E501
            f"{hotel.name} is {hotel.stars}★ at {hotel.currency} {hotel.total_price:.0f}."
        )
        return {
            "stop_city": stop_city,
            "hotel_name": hotel.name,
            "hotel_id": hotel.hotel_id,
            "stars": hotel.stars,
            "price_total": hotel.total_price,
            "currency": hotel.currency,
            "refundable": hotel.refundable,
            "amenities": list(hotel.amenities),
            "drive_hours_from_origin": round(hours_from_origin, 1),
            "drive_hours_to_destination": round(hours_to_destination, 1),
            "midpoint_score": round(midpoint_score, 4),
            "overall_score": round(overall_score, 4),
            "rationale": rationale,
        }

    @staticmethod
    def _match_corridor(origin: str, destination: str) -> tuple[RoadCorridor | None, bool]:
        for corridor in _CORRIDORS:
            if origin in corridor.endpoint_a and destination in corridor.endpoint_b:
                return corridor, False
            if origin in corridor.endpoint_b and destination in corridor.endpoint_a:
                return corridor, True
        return None, False
