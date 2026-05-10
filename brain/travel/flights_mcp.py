"""Compatibility MCP client for flight search integrations."""

from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Any

from brain.adapters.mcp.models import MCPCallResult


@dataclass
class FlightsMCPClient:
    """Small compatibility wrapper used by travel integrations and tests."""

    _base_url: str = ""

    def __init__(self, base_url: str = "") -> None:
        self._base_url = (
            base_url.rstrip("/") + "/" if base_url and not base_url.endswith("/") else base_url
        )

    @classmethod
    def from_config(cls) -> "FlightsMCPClient":
        return cls(base_url=os.getenv("SB_FLIGHTS_MCP_URL", ""))

    def is_available(self) -> bool:
        return bool(self._base_url)

    def search_flights(
        self,
        *,
        session_id: str,
        user_id: str,
        user_query: str,
        intent: str,
        cabin_class: str = "E",
        pax_info: dict[str, Any] | None = None,
        special_fare: str = "regular",
    ) -> MCPCallResult:
        _ = {
            "session_id": session_id,
            "user_id": user_id,
            "user_query": user_query,
            "intent": intent,
            "cabin_class": cabin_class,
            "pax_info": pax_info,
            "special_fare": special_fare,
        }
        return self._unavailable("search_flights")

    def fare_calendar(self, *, intent: str, cabin_class: str = "E") -> MCPCallResult:
        _ = {"intent": intent, "cabin_class": cabin_class}
        return self._unavailable("fare_calendar")

    def review_flight(self, *, contextHashKey: str) -> MCPCallResult:
        _ = contextHashKey
        return self._unavailable("review_flight")

    def baggage_info(self, *, contextHashKey: str) -> MCPCallResult:
        _ = contextHashKey
        return self._unavailable("baggage_info")

    def cancellation_penalty(self, *, contextHashKey: str) -> MCPCallResult:
        _ = contextHashKey
        return self._unavailable("cancellation_penalty")

    def date_change_penalty(self, *, contextHashKey: str) -> MCPCallResult:
        _ = contextHashKey
        return self._unavailable("date_change_penalty")

    def get_all_fares(self, *, contextHashKey: str) -> MCPCallResult:
        _ = contextHashKey
        return self._unavailable("get_all_fares")

    def flight_details(
        self,
        *,
        session_id: str,
        conversation_id: str,
        cr_id: str,
        r_key: str,
    ) -> MCPCallResult:
        _ = {
            "session_id": session_id,
            "conversation_id": conversation_id,
            "cr_id": cr_id,
            "r_key": r_key,
        }
        return self._unavailable("flight_details")

    @staticmethod
    def _unavailable(operation: str) -> MCPCallResult:
        return MCPCallResult(
            ok=False,
            output={},
            error_code="MCP_UNAVAILABLE",
            error_message=f"{operation} unavailable: no flights MCP endpoint configured",
            retryable=False,
        )
