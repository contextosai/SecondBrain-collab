"""Bounded context pack builder for travel reasoning and planning."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from brain.travel.goal_store import TravelGoalStore
from brain.travel.knowledge_graph import TravelKnowledgeGraph
from brain.travel.mock_search import MockFlightSearch, MockHotelSearch
from brain.travel.trip_spec import TravelTripSpec

_POLICY_FACTS = {
    "refundability_preferred": "Refundability should be checked before booking because fare-family rules vary.",  # noqa: E501
    "refundable_only": "Only refundable inventory should be shortlisted for this request.",
    "no_early_morning_departure": "Avoid departures before 08:00 local time.",
}


class ContextPackBuilder:
    """Builds a compact context bundle from memory, KG, policy facts, and candidates."""

    def __init__(self, db_path: Path):
        self.goal_store = TravelGoalStore(db_path)
        self.kg = TravelKnowledgeGraph(db_path)
        self.flight_search = MockFlightSearch()
        self.hotel_search = MockHotelSearch()

    def build(
        self,
        trip_spec: TravelTripSpec,
        *,
        user_id: str = "default",
        max_facts: int = 16,
        max_candidates: int = 5,
        intent_id: str = "",
        runtime_candidates: dict[str, list[dict[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        facts: list[dict[str, Any]] = []
        memory: list[dict[str, Any]] = []
        provenance_ids: list[str] = []

        prefs = self.goal_store.list_preferences(user_id=user_id, limit=20)
        for pref in prefs[:8]:
            memory.append(
                {
                    "type": "preference",
                    "category": pref.category,
                    "key": pref.key,
                    "value": pref.value,
                    "confidence": pref.confidence,
                }
            )
            provenance_ids.append(f"pref:{pref.category}:{pref.key}")

        if (
            trip_spec.origin
            and trip_spec.destination
            and len(trip_spec.origin) == 3
            and len(trip_spec.destination) == 3
        ):
            routes = self.kg.find_routes(trip_spec.origin.upper(), trip_spec.destination.upper())
            for idx, route in enumerate(routes[:2]):
                metadata = route.get("metadata")
                if not isinstance(metadata, dict):
                    metadata = {}
                facts.append(
                    {
                        "type": "route",
                        "id": route.get("edge_id", f"route:{idx}"),
                        "origin": trip_spec.origin.upper(),
                        "destination": trip_spec.destination.upper(),
                        "airlines": list(metadata.get("airlines", [])),
                        "duration_min": metadata.get("duration_min"),
                        "base_price": metadata.get("base_price"),
                    }
                )
                provenance_ids.append(str(route.get("edge_id", f"route:{idx}")))

        for hard_rule in trip_spec.hard:
            policy_text = _POLICY_FACTS.get(hard_rule)
            if policy_text:
                facts.append({"type": "policy", "id": f"policy:{hard_rule}", "text": policy_text})
                provenance_ids.append(f"policy:{hard_rule}")

        for soft_rule in trip_spec.soft[:3]:
            facts.append(
                {
                    "type": "preference_hint",
                    "id": f"hint:{soft_rule}",
                    "text": soft_rule.replace("_", " "),
                }
            )
            provenance_ids.append(f"hint:{soft_rule}")

        dep = trip_spec.dates.depart or date.today().isoformat()
        ret = trip_spec.dates.return_date or dep
        include_flights, include_hotels = self._candidate_targets_for_intent(intent_id)

        runtime_flights = self._normalize_runtime_flights(runtime_candidates)
        runtime_hotels = self._normalize_runtime_hotels(runtime_candidates)

        candidates: dict[str, list[dict[str, Any]]] = {"flights": [], "hotels": []}
        top_k = max(1, int(max_candidates))
        if include_flights and trip_spec.origin and trip_spec.destination:
            if runtime_flights:
                candidates["flights"] = runtime_flights[:top_k]
            elif self._allow_mock_flight_candidates(intent_id):
                flights = self.flight_search.search(trip_spec.origin, trip_spec.destination, dep)
                candidates["flights"] = [
                    {
                        "id": f.flight_id,
                        "airline": f.airline,
                        "stops": f.stops,
                        "duration_minutes": f.duration_minutes,
                        "price": f.price,
                        "currency": f.currency,
                        "refundable": f.refundable,
                        "source": getattr(f, "source", "mock"),
                    }
                    for f in flights[:top_k]
                ]
            provenance_ids.extend(f["id"] for f in candidates["flights"])
        if include_hotels and trip_spec.destination:
            if runtime_hotels:
                candidates["hotels"] = runtime_hotels[:top_k]
            elif self._allow_mock_hotel_candidates(intent_id):
                hotels = self.hotel_search.search(trip_spec.destination, dep, ret)
                candidates["hotels"] = [
                    {
                        "id": h.hotel_id,
                        "name": h.name,
                        "stars": h.stars,
                        "total_price": h.total_price,
                        "currency": h.currency,
                        "refundable": h.refundable,
                        "source": getattr(h, "source", "mock"),
                    }
                    for h in hotels[:top_k]
                ]
            provenance_ids.extend(h["id"] for h in candidates["hotels"])

        fact_limit = max(4, int(max_facts))
        facts = facts[:fact_limit]
        return {
            "trip_spec_id": trip_spec.trip_id,
            "facts": facts,
            "memory": memory,
            "candidates": candidates,
            "provenance_ids": provenance_ids,
            "context_budget": {
                "max_facts": fact_limit,
                "max_candidates": max(1, int(max_candidates)),
                "fact_count": len(facts),
                "memory_count": len(memory),
                "candidate_count": len(candidates["flights"]) + len(candidates["hotels"]),
            },
        }

    @staticmethod
    def _candidate_targets_for_intent(intent_id: str) -> tuple[bool, bool]:
        token = str(intent_id or "").strip().lower()
        if token == "flight_search":
            return True, False
        if token == "hotel_search":
            return False, True
        return True, True

    @staticmethod
    def _allow_mock_flight_candidates(intent_id: str) -> bool:
        token = str(intent_id or "").strip().lower()
        return token not in {"flight_search", "trip_plan", "compound"}

    @staticmethod
    def _allow_mock_hotel_candidates(intent_id: str) -> bool:
        token = str(intent_id or "").strip().lower()
        return token not in {"hotel_search", "trip_plan", "compound"}

    @staticmethod
    def _normalize_runtime_flights(
        runtime_candidates: dict[str, list[dict[str, Any]]] | None,
    ) -> list[dict[str, Any]]:
        if not isinstance(runtime_candidates, dict):
            return []
        rows = runtime_candidates.get("flights")
        if not isinstance(rows, list):
            return []
        normalized: list[dict[str, Any]] = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            normalized.append(
                {
                    "id": str(item.get("flight_id") or item.get("id") or ""),
                    "airline": item.get("airline"),
                    "stops": item.get("stops"),
                    "duration_minutes": item.get("duration_minutes"),
                    "price": item.get("price"),
                    "currency": item.get("currency", "INR"),
                    "refundable": bool(item.get("refundable", False)),
                    "source": item.get("source", "runtime"),
                }
            )
        return [row for row in normalized if row.get("id")]

    @staticmethod
    def _normalize_runtime_hotels(
        runtime_candidates: dict[str, list[dict[str, Any]]] | None,
    ) -> list[dict[str, Any]]:
        if not isinstance(runtime_candidates, dict):
            return []
        rows = runtime_candidates.get("hotels")
        if not isinstance(rows, list):
            return []
        normalized: list[dict[str, Any]] = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            normalized.append(
                {
                    "id": str(item.get("hotel_id") or item.get("id") or ""),
                    "name": item.get("name") or item.get("hotel_name"),
                    "stars": item.get("stars"),
                    "total_price": item.get("total_price") or item.get("price"),
                    "currency": item.get("currency", "INR"),
                    "refundable": bool(item.get("refundable", False)),
                    "source": item.get("source", "runtime"),
                }
            )
        return [row for row in normalized if row.get("id")]
