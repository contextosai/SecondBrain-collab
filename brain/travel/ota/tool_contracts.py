"""Consistent tool contracts for travel supplier adapters."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from brain.travel.ota.models import NormalizedOffer, ToolExecution, TripSpec


@dataclass(frozen=True)
class BookingResult:
    status: str
    booking_id: str = ""
    pnr: str = ""
    payment_redirect_url: str = ""
    penalties: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "booking_id": self.booking_id,
            "pnr": self.pnr,
            "payment_redirect_url": self.payment_redirect_url,
            "penalties": dict(self.penalties or {}),
            "metadata": dict(self.metadata or {}),
        }


class SupplierAdapter(Protocol):
    """Contract used by all LOB adapters."""

    def search_offers(
        self, query: str, trip_spec: TripSpec, *, max_results: int = 5
    ) -> ToolExecution:
        """search_* contract: must return normalized offers in ToolExecution.output_payload."""

    def book_offer(self, offer_id: str, trip_spec: TripSpec) -> ToolExecution:
        """book_* contract: returns confirmation data including booking_id/pnr when available."""

    def change_booking(self, booking_id: str, change_request: dict[str, Any]) -> ToolExecution:
        """change_* contract: returns penalties and new status."""

    def cancel_booking(self, booking_id: str) -> ToolExecution:
        """cancel_* contract: returns penalties and cancellation status."""

    def booking_status(self, booking_id: str) -> ToolExecution:
        """status_* contract: returns latest provider state."""


def offers_payload(offers: list[NormalizedOffer]) -> dict[str, Any]:
    return {
        "offers": [offer.model_dump(mode="json") for offer in offers],
        "count": len(offers),
    }
