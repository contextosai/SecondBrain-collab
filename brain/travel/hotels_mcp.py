"""Compatibility MCP client for hotel search integrations."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any

from brain.adapters.mcp.models import MCPCallResult
from brain.travel.models import HotelSearchResult

_PRICE_RE = re.compile(r"(?:₹|INR\s*)([\d,]+(?:\.\d+)?)", re.IGNORECASE)
_STAR_RE = re.compile(r"\b([1-5])\s*star\b", re.IGNORECASE)


@dataclass
class HotelsMCPClient:
    """Small compatibility wrapper used by travel integrations and tests."""

    _base_url: str = ""

    def __init__(self, base_url: str = "") -> None:
        self._base_url = (
            base_url.rstrip("/") + "/" if base_url and not base_url.endswith("/") else base_url
        )

    @classmethod
    def from_config(cls) -> "HotelsMCPClient":
        return cls(base_url=os.getenv("SB_HOTELS_MCP_URL", ""))

    def is_available(self) -> bool:
        return bool(self._base_url)

    def search_hotels(
        self,
        *,
        city: str,
        rephrased_query: str,
        intents: list[str] | None = None,
        check_in: str = "",
        check_out: str = "",
        guests: int = 1,
        rooms: int = 1,
    ) -> MCPCallResult:
        _ = {
            "city": city,
            "rephrased_query": rephrased_query,
            "intents": intents,
            "check_in": check_in,
            "check_out": check_out,
            "guests": guests,
            "rooms": rooms,
        }
        return self._unavailable("search_hotels")

    def hotel_detail(
        self, *, hotel_id: str, city: str = "", rephrased_query: str = ""
    ) -> MCPCallResult:
        _ = {"hotel_id": hotel_id, "city": city, "rephrased_query": rephrased_query}
        return self._unavailable("hotel_detail")

    def hotel_static_detail(self, *, hotel_id: str, rephrased_query: str = "") -> MCPCallResult:
        _ = {"hotel_id": hotel_id, "rephrased_query": rephrased_query}
        return self._unavailable("hotel_static_detail")

    def hotel_reviews(self, *, hotel_id: str) -> MCPCallResult:
        _ = hotel_id
        return self._unavailable("hotel_reviews")

    def hotel_price(self, *, hotel_id: str) -> MCPCallResult:
        _ = hotel_id
        return self._unavailable("hotel_price")

    def city_highlights(self, *, city: str) -> MCPCallResult:
        _ = city
        return self._unavailable("city_highlights")

    def hotel_highlights(self, *, hotel_id: str) -> MCPCallResult:
        _ = hotel_id
        return self._unavailable("hotel_highlights")

    def hotel_qna(self, *, hotel_id: str) -> MCPCallResult:
        _ = hotel_id
        return self._unavailable("hotel_qna")

    @staticmethod
    def parse_search_response(
        result: MCPCallResult | dict[str, Any] | Any,
        *,
        city: str,
        check_in: str,
        check_out: str,
    ) -> list[HotelSearchResult]:
        output = (
            result.output
            if isinstance(result, MCPCallResult)
            else getattr(result, "output", result)
        )
        if not isinstance(output, dict):
            return []

        parsed_payload = HotelsMCPClient._parse_output_payload(output)
        rows = HotelsMCPClient._extract_rows(parsed_payload)
        hotels: list[HotelSearchResult] = []
        for index, row in enumerate(rows):
            if isinstance(row, dict):
                name = str(
                    row.get("name") or row.get("hotelName") or row.get("title") or ""
                ).strip()
                if not name:
                    continue
                total_price = HotelsMCPClient._coerce_price(
                    row.get("total_price") or row.get("totalPrice") or row.get("price")
                )
                stars = HotelsMCPClient._coerce_stars(row.get("stars") or row.get("starRating"))
                amenities = row.get("amenities") if isinstance(row.get("amenities"), list) else []
                hotels.append(
                    HotelSearchResult(
                        hotel_id=str(
                            row.get("hotel_id") or row.get("hotelId") or f"hotel_{index + 1}"
                        ),
                        name=name,
                        location=str(row.get("location") or city),
                        stars=stars,
                        check_in=check_in,
                        check_out=check_out,
                        price_per_night=HotelsMCPClient._coerce_price(
                            row.get("price_per_night") or row.get("pricePerNight") or total_price
                        ),
                        total_price=total_price,
                        currency=str(row.get("currency") or "INR"),
                        amenities=[str(item) for item in amenities],
                        refundable=bool(row.get("refundable", True)),
                        source="mcp",
                    )
                )
                continue
            if isinstance(row, str):
                name = row.split("||", 1)[0].strip(" -")
                if not name:
                    continue
                hotels.append(
                    HotelSearchResult(
                        hotel_id=f"hotel_{index + 1}",
                        name=name,
                        location=city,
                        stars=HotelsMCPClient._coerce_stars(row),
                        check_in=check_in,
                        check_out=check_out,
                        price_per_night=HotelsMCPClient._coerce_price(row),
                        total_price=HotelsMCPClient._coerce_price(row),
                        currency="INR",
                        amenities=[],
                        refundable="non-refundable" not in row.lower(),
                        source="mcp",
                    )
                )
        return hotels

    @staticmethod
    def _parse_output_payload(output: dict[str, Any]) -> dict[str, Any]:
        content = output.get("content")
        if isinstance(content, list) and content and isinstance(content[0], dict):
            text_payload = content[0].get("text")
            if isinstance(text_payload, str):
                try:
                    parsed = json.loads(text_payload)
                    if isinstance(parsed, dict):
                        return parsed
                except json.JSONDecodeError:
                    pass
        return output

    @staticmethod
    def _extract_rows(payload: dict[str, Any]) -> list[Any]:
        data = payload.get("data", payload)
        if not isinstance(data, dict):
            return []
        for key in ("hotels", "resourceContextData", "resource_context_data"):
            value = data.get(key)
            if isinstance(value, list):
                return value
        meta_context = data.get("metaContext") or data.get("meta_context") or {}
        if isinstance(meta_context, dict):
            general_context = (
                meta_context.get("generalContext") or meta_context.get("general_context") or {}
            )
            if isinstance(general_context, dict):
                nested = general_context.get("data", {})
                if isinstance(nested, dict):
                    for key in ("hotels", "resourceContextData", "resource_context_data"):
                        value = nested.get(key)
                        if isinstance(value, list):
                            return value
        return []

    @staticmethod
    def _coerce_price(value: Any) -> float:
        if isinstance(value, (int, float)):
            return float(value)
        text = str(value or "")
        match = _PRICE_RE.search(text)
        if match:
            return float(match.group(1).replace(",", ""))
        text = text.replace(",", "").strip()
        try:
            return float(text)
        except ValueError:
            return 0.0

    @staticmethod
    def _coerce_stars(value: Any) -> int:
        if isinstance(value, (int, float)):
            return int(value)
        match = _STAR_RE.search(str(value or ""))
        return int(match.group(1)) if match else 0

    @staticmethod
    def _unavailable(operation: str) -> MCPCallResult:
        return MCPCallResult(
            ok=False,
            output={},
            error_code="MCP_UNAVAILABLE",
            error_message=f"{operation} unavailable: no hotels MCP endpoint configured",
            retryable=False,
        )
