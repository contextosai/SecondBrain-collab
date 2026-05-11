"""Supplier adapters for OTA travel workflows (stubs + web grounding)."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any

from brain.travel.ota.models import (
    NormalizedOffer,
    ToolCitation,
    ToolExecution,
    TravelLob,
    TripSpec,
)
from brain.travel.ota.tool_contracts import SupplierAdapter, offers_payload
from brain.web.adk_search import ADKSearchClient, WebSearchUnavailableError

logger = logging.getLogger(__name__)

_FLIGHT_ROUTE_RE = re.compile(
    r"FLIGHT:\s*(?P<airline>.+?)\s+(?P<flight_number>[A-Z0-9-]+):\s*"
    r"(?P<origin_city>.+?)\s+\((?P<origin>[A-Z]{3})\)\s*(?:→|->|=>|-)\s*"
    r"(?P<destination_city>.+?)\s+\((?P<destination>[A-Z]{3})\)",
    re.IGNORECASE,
)
_FLIGHT_PRICE_RE = re.compile(
    r"(?:FARE:\s*)?(?:₹|INR\s*)(?P<price>[\d,]+(?:\.\d+)?)", re.IGNORECASE
)


class MCPFlightsAdapter(SupplierAdapter):
    """Adapter that normalizes flight MCP responses into OTA offers."""

    def __init__(self, client: Any | None = None):
        self.client = client

    def search_offers(
        self, query: str, trip_spec: TripSpec, *, max_results: int = 5
    ) -> ToolExecution:
        if self.client is None:
            try:
                from brain.travel.flights_mcp import FlightsMCPClient

                self.client = FlightsMCPClient.from_config()
            except Exception as exc:
                return ToolExecution(
                    tool_name="search_flights",
                    status="unavailable",
                    action="search",
                    input_payload={"query": query},
                    error=str(exc),
                )

        if not getattr(self.client, "is_available", lambda: False)():
            return ToolExecution(
                tool_name="search_flights",
                status="unavailable",
                action="search",
                input_payload={"query": query},
                error="Flights MCP client is unavailable.",
            )

        first_leg = trip_spec.legs[0] if trip_spec.legs else None
        intent = (
            f"{first_leg.origin}-{first_leg.destination}-{first_leg.date.replace('-', '')}"
            if first_leg and first_leg.origin and first_leg.destination and first_leg.date
            else query
        )
        result = self.client.search_flights(
            session_id="ota_search",
            user_id="secondbrain",
            user_query=query,
            intent=intent,
            cabin_class="E",
        )
        output = getattr(result, "output", {}) if getattr(result, "ok", False) else {}
        offers = self._normalize_search(
            output,
            max_results=max_results,
            requested_origin=getattr(first_leg, "origin", ""),
            requested_destination=getattr(first_leg, "destination", ""),
        )
        status = "ok" if offers else "unavailable"
        error = "" if offers else "Flights MCP returned no matching offers."
        return ToolExecution(
            tool_name="search_flights",
            status=status,
            action="search",
            input_payload={"query": query, "intent": intent},
            output_payload=offers_payload(offers),
            error=error,
            handoff_required=bool(offers),
        )

    def book_offer(self, offer_id: str, trip_spec: TripSpec) -> ToolExecution:
        return StubSupplierAdapter(TravelLob.FLIGHTS).book_offer(offer_id, trip_spec)

    def change_booking(self, booking_id: str, change_request: dict[str, Any]) -> ToolExecution:
        return StubSupplierAdapter(TravelLob.FLIGHTS).change_booking(booking_id, change_request)

    def cancel_booking(self, booking_id: str) -> ToolExecution:
        return StubSupplierAdapter(TravelLob.FLIGHTS).cancel_booking(booking_id)

    def booking_status(self, booking_id: str) -> ToolExecution:
        return StubSupplierAdapter(TravelLob.FLIGHTS).booking_status(booking_id)

    def _normalize_search(
        self,
        payload: dict[str, Any],
        *,
        max_results: int,
        requested_origin: str = "",
        requested_destination: str = "",
    ) -> list[NormalizedOffer]:
        requested_origin = requested_origin.strip().upper()
        requested_destination = requested_destination.strip().upper()
        flight_rows = self._extract_resource_rows(payload)
        offers: list[NormalizedOffer] = []
        for index, row in enumerate(flight_rows):
            match = _FLIGHT_ROUTE_RE.search(row)
            if not match:
                continue
            origin = match.group("origin").upper()
            destination = match.group("destination").upper()
            if requested_origin and origin != requested_origin:
                continue
            if requested_destination and destination != requested_destination:
                continue
            price_match = _FLIGHT_PRICE_RE.search(row)
            price = (
                float(price_match.group("price").replace(",", ""))
                if price_match is not None
                else 0.0
            )
            airline = match.group("airline").strip()
            flight_number = match.group("flight_number").strip()
            destination_city = match.group("destination_city").strip()
            offers.append(
                NormalizedOffer(
                    lob=TravelLob.FLIGHTS,
                    offer_id=f"mcp_flight_{index + 1}",
                    provider="flights_mcp",
                    title=f"{airline} {flight_number} to {destination_city}",
                    total_price=price,
                    currency="INR",
                    refundable="refundable" in row.lower() and "non-refundable" not in row.lower(),
                    score=round(1.0 - (index * 0.05), 3),
                    rationale=[row],
                    metadata={
                        "origin": origin,
                        "destination": destination,
                        "raw_text": row,
                    },
                )
            )
            if len(offers) >= max(1, int(max_results)):
                break
        return offers

    @staticmethod
    def _extract_resource_rows(payload: dict[str, Any]) -> list[str]:
        content = payload.get("content") if isinstance(payload, dict) else None
        if not isinstance(content, list):
            return []
        rows: list[str] = []
        for item in content:
            if not isinstance(item, dict):
                continue
            text_payload = item.get("text")
            if not isinstance(text_payload, str):
                continue
            try:
                parsed = json.loads(text_payload)
            except (TypeError, ValueError):
                continue
            data = parsed.get("data", {}) if isinstance(parsed, dict) else {}
            resource_rows = data.get("resource_context_data", []) if isinstance(data, dict) else []
            if isinstance(resource_rows, list):
                rows.extend(str(row) for row in resource_rows if isinstance(row, str))
        return rows


class StubSupplierAdapter(SupplierAdapter):
    """Deterministic stub adapter for non-MCP lines of business."""

    def __init__(self, lob: TravelLob):
        self.lob = lob

    def search_offers(
        self, query: str, trip_spec: TripSpec, *, max_results: int = 5
    ) -> ToolExecution:
        seed = hashlib.sha1(f"{self.lob.value}:{query}".encode("utf-8")).hexdigest()
        offers: list[NormalizedOffer] = []
        for idx in range(max(3, min(7, max_results))):
            base = int(seed[idx * 2 : (idx * 2) + 2], 16)
            offers.append(
                NormalizedOffer(
                    lob=self.lob,
                    offer_id=f"{self.lob.value}_{idx + 1}",
                    provider=f"stub_{self.lob.value}",
                    title=f"{self.lob.value.title()} option {idx + 1}",
                    total_price=float(2500 + (base * 80)),
                    currency="INR",
                    refundable=(idx % 2 == 0),
                    score=round(0.9 - (idx * 0.08), 3),
                    rationale=[
                        "Supplier API pending integration",
                        "Stubbed offer for planning continuity",
                    ],
                )
            )
        return ToolExecution(
            tool_name=f"search_{self.lob.value}",
            status="ok",
            action="search",
            output_payload=offers_payload(offers),
            handoff_required=True,
        )

    def book_offer(self, offer_id: str, trip_spec: TripSpec) -> ToolExecution:
        _ = trip_spec
        booking_id = (
            f"{self.lob.value[:3]}_{hashlib.sha1(offer_id.encode('utf-8')).hexdigest()[:10]}"
        )
        return ToolExecution(
            tool_name=f"book_{self.lob.value}",
            status="ok",
            action="book",
            output_payload={
                "booking_id": booking_id,
                "pnr": booking_id.upper(),
                "status": "pending_payment_redirect",
                "payment_redirect_url": f"https://payments.example.com/{self.lob.value}/{booking_id}",
                "note": "Payment collection is always redirected to secure hosted provider pages.",
            },
            handoff_required=True,
        )

    def change_booking(self, booking_id: str, change_request: dict[str, Any]) -> ToolExecution:
        _ = change_request
        return ToolExecution(
            tool_name=f"change_{self.lob.value}",
            status="ok",
            action="change",
            output_payload={
                "booking_id": booking_id,
                "status": "change_requested",
                "penalties": {
                    "amount": 0.0,
                    "currency": "INR",
                    "policy": "unknown; requires provider confirmation",
                },
            },
            handoff_required=True,
        )

    def cancel_booking(self, booking_id: str) -> ToolExecution:
        return ToolExecution(
            tool_name=f"cancel_{self.lob.value}",
            status="ok",
            action="cancel",
            output_payload={
                "booking_id": booking_id,
                "status": "cancel_requested",
                "penalties": {
                    "amount": 0.0,
                    "currency": "INR",
                    "policy": "unknown; requires provider confirmation",
                },
            },
            handoff_required=True,
        )

    def booking_status(self, booking_id: str) -> ToolExecution:
        return ToolExecution(
            tool_name=f"status_{self.lob.value}",
            status="ok",
            action="status",
            output_payload={"booking_id": booking_id, "status": "provider_confirmation_required"},
            handoff_required=True,
        )


class WebSearchAdapter:
    """Optional web grounding adapter using ADK google_search with safe fallback."""

    def __init__(
        self,
        *,
        enabled: bool | None = None,
        adk_client: ADKSearchClient | None = None,
        fallback_client: Any | None = None,
    ):
        env_enabled = os.getenv("SB_TRAVEL_WEB_SEARCH_ENABLED", "").lower() in {"1", "true", "yes"}
        self.enabled = env_enabled if enabled is None else bool(enabled)
        self.adk_client = adk_client or ADKSearchClient()
        self.fallback_client = fallback_client

    def web_search(
        self, query: str, recency_days: int = 30, locale: str = "en-IN"
    ) -> ToolExecution:
        input_payload = {"query": query, "recency_days": recency_days, "locale": locale}
        if not self.enabled:
            return ToolExecution(
                tool_name="web_search",
                status="unavailable",
                action="search",
                input_payload=input_payload,
                error="Web grounding disabled by feature flag.",
            )
        try:
            result = self.adk_client.search(query)
            citations = [
                ToolCitation(
                    title=item.get("title", ""),
                    snippet=item.get("snippet", ""),
                    url=item.get("url", ""),
                    date=datetime.now(timezone.utc).date().isoformat(),
                )
                for item in result.sources
            ]
            return ToolExecution(
                tool_name="web_search",
                status="ok",
                action="search",
                input_payload=input_payload,
                output_payload={
                    "answer": result.answer_text,
                    "sources": [c.model_dump(mode="json") for c in citations],
                },
                citations=citations,
            )
        except WebSearchUnavailableError as exc:
            logger.debug("web_search unavailable: %s", exc)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("web_search adapter failed: %s", exc)

        if self.fallback_client is not None and hasattr(self.fallback_client, "search"):
            try:
                fallback_result = self.fallback_client.search(query)
                sources = list(getattr(fallback_result, "sources", []))
                citations = [
                    ToolCitation(
                        title=str(item.get("title", "")),
                        snippet=str(item.get("snippet", "")),
                        url=str(item.get("url", "")),
                        date=str(item.get("date", "")),
                    )
                    for item in sources
                    if isinstance(item, dict)
                ]
                return ToolExecution(
                    tool_name="web_search",
                    status="ok",
                    action="search",
                    input_payload=input_payload,
                    output_payload={
                        "answer": getattr(fallback_result, "answer_text", ""),
                        "sources": sources,
                    },
                    citations=citations,
                )
            except Exception as exc:  # pragma: no cover - fallback resilience
                logger.warning("fallback web search failed: %s", exc)

        return ToolExecution(
            tool_name="web_search",
            status="unavailable",
            action="search",
            input_payload=input_payload,
            error="Web grounding unavailable; continue with local knowledge and provider confirmation.",  # noqa: E501
        )


def build_default_adapters() -> dict[TravelLob, SupplierAdapter]:
    adapters: dict[TravelLob, SupplierAdapter] = {
        TravelLob.FLIGHTS: MCPFlightsAdapter(),
        TravelLob.HOTELS: StubSupplierAdapter(TravelLob.HOTELS),
    }
    for lob in (
        TravelLob.PACKAGES,
        TravelLob.TRAINS,
        TravelLob.BUSES,
        TravelLob.CABS,
        TravelLob.ACTIVITIES,
        TravelLob.VISA,
        TravelLob.CRUISE,
        TravelLob.FOREX,
        TravelLob.INSURANCE,
        TravelLob.CORPORATE,
    ):
        adapters[lob] = StubSupplierAdapter(lob)
    return adapters
