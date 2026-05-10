"""Pydantic types for Maps Grounding request / response."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field


class GroundingCitation(BaseModel):
    """A single grounded source from Google Maps."""

    title: str = ""
    uri: str = ""
    place_id: Optional[str] = None
    review_id: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"title": self.title, "uri": self.uri}
        if self.place_id:
            d["place_id"] = self.place_id
        if self.review_id:
            d["review_id"] = self.review_id
        return d


class MapsGroundingRequest(BaseModel):
    """Input to the Maps Grounding capability."""

    query: str
    lat: Optional[float] = Field(default=None, description="Latitude for location context")
    lng: Optional[float] = Field(default=None, description="Longitude for location context")
    locale: Optional[str] = Field(default=None, description="BCP-47 locale e.g. 'en-IN'")
    user_context: Optional[str] = Field(
        default=None,
        description="Non-PII preference context e.g. 'vegetarian, budget traveller'",
    )
    enable_widget: bool = Field(
        default=False,
        description="Request a Google Maps widget context token",
    )

    def cache_key(self, model: str) -> str:
        """Stable cache key for deduplication."""
        import hashlib

        lat_r = round(self.lat, 2) if self.lat is not None else "none"
        lng_r = round(self.lng, 2) if self.lng is not None else "none"
        raw = f"{self.query.lower().strip()}|{lat_r}|{lng_r}|{model}|{self.enable_widget}"
        return hashlib.sha256(raw.encode()).hexdigest()


class MapsGroundingResponse(BaseModel):
    """Output from the Maps Grounding capability."""

    text: str = ""
    grounded: bool = False
    citations: list[GroundingCitation] = Field(default_factory=list)
    widget_context_token: Optional[str] = None
    provider: str = "gemini_api"
    model: str = ""
    latency_ms: float = 0.0
    error_type: Optional[str] = None
    error_message: Optional[str] = None
    raw_grounding_metadata: Optional[dict[str, Any]] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "grounded": self.grounded,
            "citations": [c.to_dict() for c in self.citations],
            "widget_context_token": self.widget_context_token,
            "provider": self.provider,
            "model": self.model,
            "latency_ms": self.latency_ms,
            "error_type": self.error_type,
            "error_message": self.error_message,
        }
