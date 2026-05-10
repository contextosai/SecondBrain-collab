"""Monte Carlo risk simulation for travel plans."""

from __future__ import annotations

import random
from pathlib import Path

from brain.state.event_log import EventLog
from brain.travel.models import SimulationResult, TravelPlan
from brain.travel.plan_store import TravelPlanStore


class TravelSimulator:
    """Monte Carlo simulator for evaluating travel plan risk."""

    def __init__(
        self,
        db_path: Path,
        *,
        event_log: EventLog | None = None,
    ):
        self.plan_store = TravelPlanStore(db_path, event_log=event_log)
        self.event_log = event_log

    def simulate(
        self,
        plan_id: str,
        num_simulations: int = 100,
        *,
        seed: int | None = None,
    ) -> SimulationResult:
        plan = self.plan_store.get(plan_id)
        if plan is None:
            raise ValueError(f"Plan not found: {plan_id}")

        rng = random.Random(seed)

        # Compute base risk factors from plan components
        total_stops = 0
        has_refundable_flight = False
        has_refundable_hotel = False
        for comp in plan.components:
            details = comp.details
            if comp.component_type == "flight":
                total_stops += details.get("stops", 0)
                if details.get("refundable", False):
                    has_refundable_flight = True
            elif comp.component_type == "hotel":
                if details.get("refundable", False):
                    has_refundable_hotel = True

        # Base probabilities
        base_delay_prob = 0.15 + (0.10 * total_stops)
        base_cancel_prob = 0.02

        delay_count = 0
        cancel_count = 0
        total_delay_minutes = 0

        for _ in range(num_simulations):
            # Simulate delay
            if rng.random() < base_delay_prob:
                delay_count += 1
                delay_mins = rng.gauss(45, 20)
                total_delay_minutes += max(0, delay_mins)

            # Simulate cancellation
            if rng.random() < base_cancel_prob:
                cancel_count += 1

        delay_probability = delay_count / num_simulations
        cancellation_probability = cancel_count / num_simulations
        avg_delay = total_delay_minutes / max(delay_count, 1)

        # Refund complexity: 0.0 (easy) to 1.0 (hard)
        refund_complexity = 0.5
        if has_refundable_flight and has_refundable_hotel:
            refund_complexity = 0.1
        elif has_refundable_flight or has_refundable_hotel:
            refund_complexity = 0.3
        elif total_stops > 0:
            refund_complexity = 0.7

        # Risk penalty = weighted combination
        risk_penalty = (
            0.3 * delay_probability + 0.5 * cancellation_probability + 0.2 * refund_complexity
        )

        # Adjusted score from plan's base score
        base_score = plan.scores.get("total", 0.5)
        adjusted_score = base_score - risk_penalty

        result = SimulationResult(
            plan_id=plan_id,
            num_simulations=num_simulations,
            delay_probability=round(delay_probability, 4),
            cancellation_probability=round(cancellation_probability, 4),
            avg_delay_minutes=round(avg_delay, 2),
            refund_complexity_score=round(refund_complexity, 4),
            risk_penalty=round(risk_penalty, 4),
            adjusted_score=round(adjusted_score, 4),
        )

        # Persist risk data to plan
        risks = result.to_dict()
        scores = dict(plan.scores)
        scores["adjusted_total"] = result.adjusted_score
        scores["risk_penalty"] = result.risk_penalty
        self.plan_store.update_risks(plan_id, risks, scores)
        self.plan_store.update_status(plan_id, "simulated")

        return result

    def simulate_all_for_goal(
        self,
        goal_id: str,
        num_simulations: int = 100,
        *,
        seed: int | None = None,
    ) -> list[SimulationResult]:
        plans = self.plan_store.list_by_goal(goal_id, status="candidate")
        results = []
        for i, plan in enumerate(plans):
            plan_seed = (seed + i * 42) if seed is not None else None
            result = self.simulate(plan.plan_id, num_simulations, seed=plan_seed)
            results.append(result)
        return results

    def re_rank_plans(self, goal_id: str) -> TravelPlan | None:
        """Re-rank simulated plans and mark top one as recommended."""
        plans = self.plan_store.list_by_goal(goal_id, status="simulated")
        if not plans:
            return None

        # Sort by adjusted score descending
        ranked = sorted(
            plans,
            key=lambda p: p.scores.get("adjusted_total", p.scores.get("total", 0)),
            reverse=True,
        )

        # Mark top plan as recommended
        top = ranked[0]
        self.plan_store.update_status(top.plan_id, "recommended")

        if self.event_log:
            self.event_log.log_event(
                event_type="travel_plan_recommended",
                actor="system",
                inputs={"goal_id": goal_id, "plans_evaluated": len(ranked)},
                outputs={
                    "recommended_plan_id": top.plan_id,
                    "adjusted_score": top.scores.get("adjusted_total"),
                },
                status="completed",
                trace_id=f"travel:recommend:{goal_id}",
                metadata={"source": "TravelSimulator"},
            )

        return self.plan_store.get(top.plan_id)
