"""Maps Grounding for travel planning.

Integrates Gemini Grounding with Google Maps to fetch fresh, factual,
location-aware info (places, hours, review summaries) with citations.

Quick start
-----------
    from brain.travel.grounding import GeminiMapsGrounder, MapsGroundingRequest

    grounder = GeminiMapsGrounder.from_env()
    response = grounder.ground(MapsGroundingRequest(
        query="Best vegetarian restaurants near Colaba, Mumbai",
        lat=18.9220, lng=72.8347,
    ))
    print(response.text)
    for c in response.citations:
        print(c.title, c.uri)
"""

from .types import MapsGroundingRequest, MapsGroundingResponse, GroundingCitation
from .gemini_maps import GeminiMapsGrounder
from .policy import needs_maps_grounding
from .cache import GroundingCache

__all__ = [
    "GeminiMapsGrounder",
    "GroundingCache",
    "GroundingCitation",
    "MapsGroundingRequest",
    "MapsGroundingResponse",
    "needs_maps_grounding",
]
