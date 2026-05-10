"""Constraint-based travel planner with multi-objective scoring."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from brain.state.event_log import EventLog
from brain.travel.goal_store import TravelGoalStore
from brain.travel.knowledge_graph import TravelKnowledgeGraph
from brain.travel.mock_search import MockFlightSearch, MockHotelSearch
from brain.travel.models import (
    FlightSearchResult,
    HotelSearchResult,
    TravelGoal,
    TravelPlan,
    TravelPlanComponent,
)
from brain.travel.plan_store import TravelPlanStore


class TravelConstraintChecker:
    """Hard constraint filtering for travel plan candidates."""

    @staticmethod
    def check_budget(total_cost: float, budget_amount: float) -> bool:
        if budget_amount <= 0:
            return True  # No budget constraint
        return total_cost <= budget_amount

    @staticmethod
    def check_date_feasibility(flight: FlightSearchResult, date_start: str, date_end: str) -> bool:
        if not date_start:
            return True
        dep_date = flight.departure[:10]
        return dep_date >= date_start[:10]

    @staticmethod
    def check_preferences(
        flight: FlightSearchResult,
        hotel: HotelSearchResult,
        preferences: dict[str, Any],
    ) -> bool:
        if preferences.get("direct_flights_only") and flight.stops > 0:
            return False
        min_stars = preferences.get("min_hotel_stars", 0)
        if min_stars and hotel.stars < min_stars:
            return False
        if preferences.get("refundable_only") and (not flight.refundable or not hotel.refundable):
            return False
        return True

    @staticmethod
    def check_constraints(
        flight: FlightSearchResult,
        hotel: HotelSearchResult,
        constraints: dict[str, Any],
    ) -> bool:
        max_layover = constraints.get("max_layover_hours")
        if max_layover is not None and flight.stops > 0:
            # Rough estimate: each stop adds ~45 min layover
            estimated_layover_hours = flight.stops * 0.75
            if estimated_layover_hours > max_layover:
                return False
        max_flight_duration = constraints.get("max_flight_duration_minutes")
        if max_flight_duration is not None and flight.duration_minutes > max_flight_duration:
            return False
        min_depart_hour = constraints.get("min_depart_hour")
        if min_depart_hour is not None:
            try:
                dep_hour = int(str(flight.departure)[11:13])
            except (TypeError, ValueError):
                dep_hour = 0
            if dep_hour < int(min_depart_hour):
                return False
        max_depart_hour = constraints.get("max_depart_hour")
        if max_depart_hour is not None:
            try:
                dep_hour = int(str(flight.departure)[11:13])
            except (TypeError, ValueError):
                dep_hour = 23
            if dep_hour > int(max_depart_hour):
                return False
        return True

    def passes_all(
        self,
        flight: FlightSearchResult,
        hotel: HotelSearchResult,
        goal: TravelGoal,
    ) -> bool:
        total = flight.price + hotel.total_price
        if not self.check_budget(total, goal.budget_amount):
            return False
        if not self.check_date_feasibility(flight, goal.date_start, goal.date_end):
            return False
        if not self.check_preferences(flight, hotel, goal.preferences):
            return False
        if not self.check_constraints(flight, hotel, goal.constraints):
            return False
        return True


class TravelPlanScorer:
    """Multi-objective scoring for travel plan candidates."""

    DEFAULT_WEIGHTS = {
        "price": 0.35,
        "comfort": 0.25,
        "margin": 0.20,
        "preference": 0.15,
        "risk": 0.05,
    }

    def __init__(self, weights: dict[str, float] | None = None):
        self.weights = weights or dict(self.DEFAULT_WEIGHTS)

    def score(
        self,
        flight: FlightSearchResult,
        hotel: HotelSearchResult,
        goal: TravelGoal,
        *,
        max_price: float = 1.0,
    ) -> dict[str, float]:
        total_cost = flight.price + hotel.total_price

        # Price score: lower is better (inverted)
        price_score = max(0.0, 1.0 - (total_cost / max(max_price, 1.0)))

        # Comfort score: hotel stars + direct flight bonus
        star_score = hotel.stars / 5.0
        direct_bonus = 0.2 if flight.stops == 0 else 0.0
        comfort_score = min(1.0, star_score + direct_bonus)

        # Budget margin score
        if goal.budget_amount > 0:
            margin = (goal.budget_amount - total_cost) / goal.budget_amount
            margin_score = max(0.0, min(1.0, margin))
        else:
            margin_score = 0.5

        # Preference alignment
        pref_score = 1.0
        if goal.preferences.get("direct_flights_only") and flight.stops > 0:
            pref_score -= 0.4
        min_stars = goal.preferences.get("min_hotel_stars", 0)
        if min_stars and hotel.stars < min_stars:
            pref_score -= 0.3
        if goal.preferences.get("refundable_only") and not flight.refundable:
            pref_score -= 0.2
        pref_score = max(0.0, pref_score)

        # Risk penalty: refundable flights/hotels are safer
        risk_penalty = 0.0
        if not flight.refundable:
            risk_penalty += 0.3
        if not hotel.refundable:
            risk_penalty += 0.2
        if flight.stops > 0:
            risk_penalty += 0.1 * flight.stops

        # Adjust weights dynamically based on traveler profile
        weights = dict(self.weights)
        profile = goal.preferences.get("traveler_profile", "unknown")
        if profile == "budget":
            weights["price"] = 0.50
            weights["comfort"] = 0.10
        elif profile == "luxury":
            weights["price"] = 0.10
            weights["comfort"] = 0.50
        elif profile == "family":
            weights["risk"] = 0.15
            weights["comfort"] = 0.30
        elif profile == "business":
            weights["margin"] = 0.10
            weights["preference"] = 0.30

        total_score = (
            weights["price"] * price_score
            + weights["comfort"] * comfort_score
            + weights["margin"] * margin_score
            + weights["preference"] * pref_score
            - weights["risk"] * risk_penalty
        )

        return {
            "total": round(total_score, 4),
            "price_score": round(price_score, 4),
            "comfort_score": round(comfort_score, 4),
            "margin_score": round(margin_score, 4),
            "preference_score": round(pref_score, 4),
            "risk_penalty": round(risk_penalty, 4),
        }


class TravelPlanner:
    """Orchestrates plan generation: search -> filter -> score -> persist."""

    def __init__(
        self,
        db_path: Path,
        *,
        event_log: EventLog | None = None,
        top_n: int = 5,
    ):
        self.goal_store = TravelGoalStore(db_path, event_log=event_log)
        self.plan_store = TravelPlanStore(db_path, event_log=event_log)
        self.knowledge_graph = TravelKnowledgeGraph(db_path)
        self.flight_search = MockFlightSearch()
        self.hotel_search = MockHotelSearch()
        self.constraint_checker = TravelConstraintChecker()
        self.scorer = TravelPlanScorer()
        self.top_n = top_n
        self.event_log = event_log

    def generate_plans(self, goal_id: str) -> list[TravelPlan]:
        goal = self.goal_store.get_goal(goal_id)
        if goal is None:
            raise ValueError(f"Goal not found: {goal_id}")

        flights = self._search_flights(goal)
        hotels = self.hotel_search.search(goal.destination, goal.date_start, goal.date_end)

        if not flights or not hotels:
            return []

        # Compute max price for normalization
        max_price = max(f.price + h.total_price for f in flights for h in hotels)

        # Generate cartesian product, filter, score
        candidates: list[tuple[float, FlightSearchResult, HotelSearchResult, dict[str, float]]] = []
        for flight in flights:
            for hotel in hotels:
                if not self.constraint_checker.passes_all(flight, hotel, goal):
                    continue
                scores = self.scorer.score(flight, hotel, goal, max_price=max_price)
                candidates.append((scores["total"], flight, hotel, scores))

        # Sort by total score descending
        candidates.sort(key=lambda c: c[0], reverse=True)

        # Persist top N
        plans: list[TravelPlan] = []
        for i, (_, flight, hotel, scores) in enumerate(candidates[: self.top_n]):
            total_cost = round(flight.price + hotel.total_price, 2)
            plan = TravelPlan(
                plan_id="",
                goal_id=goal_id,
                plan_version=i + 1,
                status="candidate",
                total_cost=total_cost,
                currency="INR",
                components=[
                    TravelPlanComponent(
                        component_type="flight",
                        provider=flight.airline,
                        details=flight.to_dict(),
                        cost=flight.price,
                    ),
                    TravelPlanComponent(
                        component_type="hotel",
                        provider=hotel.name,
                        details=hotel.to_dict(),
                        cost=hotel.total_price,
                    ),
                ],
                scores=scores,
                metadata={"rank": i + 1},
            )
            stored = self.plan_store.add(plan)
            plans.append(stored)

        # Log event
        if self.event_log:
            self.event_log.log_event(
                event_type="travel_plans_generated",
                actor="system",
                inputs={
                    "goal_id": goal_id,
                    "flights_found": len(flights),
                    "hotels_found": len(hotels),
                },
                outputs={"candidates_total": len(candidates), "plans_persisted": len(plans)},
                status="completed",
                trace_id=f"travel:generate_plans:{goal_id}",
                metadata={"source": "TravelPlanner"},
            )

        return plans

    def _search_flights(self, goal: TravelGoal) -> list[FlightSearchResult]:
        seat_class = str(goal.preferences.get("seat_class", "economy"))
        origin_code = str(goal.origin or "").strip().upper()
        dest_code = str(goal.destination or "").strip().upper()
        if len(origin_code) == 3 and len(dest_code) == 3:
            try:
                routes = self.knowledge_graph.find_routes(origin_code, dest_code)
            except Exception:
                routes = []
            if not routes:
                try:
                    self.knowledge_graph.seed_airports()
                    self.knowledge_graph.seed_routes()
                    routes = self.knowledge_graph.find_routes(origin_code, dest_code)
                except Exception:
                    routes = []
            if routes:
                metadata = routes[0].get("metadata")
                if isinstance(metadata, dict):
                    route_metadata = dict(metadata)
                    route_metadata.setdefault("from", origin_code)
                    route_metadata.setdefault("to", dest_code)
                    flights = self.flight_search.search_from_route(
                        route_metadata=route_metadata,
                        date=goal.date_start,
                        seat_class=seat_class,
                    )
                    if flights:
                        return flights
        return self.flight_search.search(
            goal.origin,
            goal.destination,
            goal.date_start,
            seat_class=seat_class,
        )
