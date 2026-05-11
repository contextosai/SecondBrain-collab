"""Typed content retrieval for travel semantic runtime."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from brain.travel.content_retrieval.schemas import (
    ContentBundle,
    ContentEntity,
    ContentFact,
    PolicySnippet,
)
from brain.travel.knowledge_graph import TravelKnowledgeGraph
from brain.travel.trip_spec import TravelTripSpec

_POLICY_TEXT = {
    "refundability_preferred": "Prefer refundable options and verify fare-family cancellation terms before payment.",  # noqa: E501
    "refundable_only": "Only refundable inventory should be shortlisted.",
    "no_early_morning_departure": "Avoid departures before 08:00 local time for this itinerary.",
}


class TravelContentRetrievalService:
    """Builds evidence bundles for planner/verifier/response layers."""

    def __init__(self, db_path: Path):
        self.kg = TravelKnowledgeGraph(db_path)

    def retrieve(
        self, *, trip_spec: TravelTripSpec, intent_id: str, top_k: int = 5
    ) -> ContentBundle:
        entities: list[ContentEntity] = []
        facts: list[ContentFact] = []
        policy_snippets: list[PolicySnippet] = []
        citations: list[str] = []

        if trip_spec.destination:
            entities.append(
                ContentEntity(
                    entity_id=f"destination:{trip_spec.destination.lower()}",
                    entity_type="Destination",
                    name=trip_spec.destination,
                    attrs={"intent": intent_id},
                )
            )

        origin_code = trip_spec.origin.upper()
        dest_code = trip_spec.destination.upper()
        if len(origin_code) == 3 and len(dest_code) == 3:
            routes = self.kg.find_routes(origin_code, dest_code)
            for idx, route in enumerate(routes[: max(1, int(top_k))]):
                edge_id = str(route.get("edge_id", f"route:{idx}"))
                metadata = route.get("metadata")
                if not isinstance(metadata, dict):
                    metadata = {}
                entities.append(
                    ContentEntity(
                        entity_id=edge_id,
                        entity_type="FlightRoute",
                        name=f"{origin_code}->{dest_code}",
                        attrs={"airlines": list(metadata.get("airlines", []))},
                    )
                )
                facts.append(
                    ContentFact(
                        fact_id=f"{edge_id}:duration",
                        subject_id=edge_id,
                        predicate="duration_min",
                        value=str(metadata.get("duration_min", "")),
                        confidence=0.88,
                        citation=edge_id,
                    )
                )
                facts.append(
                    ContentFact(
                        fact_id=f"{edge_id}:base_price",
                        subject_id=edge_id,
                        predicate="base_price",
                        value=str(metadata.get("base_price", "")),
                        confidence=0.86,
                        citation=edge_id,
                    )
                )
                citations.append(edge_id)

        destination_hotels = []
        if trip_spec.destination:
            destination_hotels = self.kg.get_hotels_by_location(trip_spec.destination)
        for idx, hotel in enumerate(destination_hotels[: max(1, int(top_k))]):
            node_id = str(hotel.get("node_id", f"hotel:{idx}"))
            name = str(hotel.get("name", "Hotel"))
            entities.append(
                ContentEntity(
                    entity_id=node_id,
                    entity_type="Hotel",
                    name=name,
                    attrs={"location": trip_spec.destination},
                )
            )
            citations.append(node_id)

        for rule in trip_spec.hard:
            if rule in _POLICY_TEXT:
                policy_snippets.append(
                    PolicySnippet(
                        policy_id=f"policy:{rule}",
                        text=_POLICY_TEXT[rule],
                        source="travel_policy_rules",
                        confidence=0.92,
                    )
                )

        if trip_spec.budget.total > 0:
            facts.append(
                ContentFact(
                    fact_id="budget:total",
                    subject_id=trip_spec.trip_id,
                    predicate="budget_total_inr",
                    value=f"{trip_spec.budget.total:.0f}",
                    confidence=0.95,
                    citation="trip_spec",
                )
            )
            citations.append("trip_spec")

        citations = list(dict.fromkeys(citations))
        confidence = 0.5
        if entities:
            confidence += 0.2
        if facts:
            confidence += 0.2
        if policy_snippets:
            confidence += 0.05
        return ContentBundle(
            entities=entities,
            facts=facts,
            policy_snippets=policy_snippets,
            citations=citations,
            freshness=datetime.now(timezone.utc).isoformat(),
            confidence=min(0.98, confidence),
        )
