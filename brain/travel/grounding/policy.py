"""Gating policy for Maps Grounding.

``needs_maps_grounding(query, travel_context)`` returns True when the query
has geo/location intent that would benefit from fresh, factual Maps data.
Grounding is off by default and only invoked when geo intent is detected.
"""

from __future__ import annotations

import re
from typing import Any

# Keywords that strongly signal geo / location intent
_GEO_KEYWORDS: frozenset[str] = frozenset(
    {
        # proximity
        "near me",
        "nearby",
        "closest",
        "nearest",
        "around me",
        "walking distance",
        # places / POI
        "restaurant",
        "cafe",
        "coffee shop",
        "hotel",
        "hostel",
        "museum",
        "attraction",
        "park",
        "beach",
        "temple",
        "mall",
        "market",
        "bar",
        "pub",
        "rooftop",
        "things to do",
        "places to visit",
        "sightseeing",
        "tourist spot",
        # geo questions
        "opening hours",
        "open now",
        "closing time",
        "hours of operation",
        "address",
        "directions",
        "how to get to",
        "distance from",
        "route to",
        "how far",
        "travel time",
        "commute",
        # geo-specific travel
        "neighbourhood",
        "neighborhood",
        "area",
        "district",
        "locality",
        "where to eat",
        "where to stay",
        "where to go",
        "best in",
        "top in",
        "popular in",
        # maps
        "map",
        "navigate",
        "gps",
        "location",
    }
)

# Patterns for "X in <City>" / "X near <Location>"
_GEO_PATTERN = re.compile(
    r"\b(in|near|around|at|close to|within)\s+[A-Z][a-z]",
    re.IGNORECASE,
)


def needs_maps_grounding(
    query: str,
    travel_context: Any = None,  # noqa: ARG001 — reserved for future use
    *,
    override: bool | None = None,
) -> bool:
    """Return True when Maps Grounding should be invoked for this query.

    Args:
        query: The user's query string.
        travel_context: Optional structured travel context (destination, prefs…).
        override: If not None, directly sets the return value (for debugging).
    """
    if override is not None:
        return override

    lower = query.lower()

    # Keyword match
    for kw in _GEO_KEYWORDS:
        if kw in lower:
            return True

    # Pattern match: "restaurants in Goa", "hotels near Connaught Place"
    if _GEO_PATTERN.search(query):
        return True

    return False
