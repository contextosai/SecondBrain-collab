"""Transparent lane schedulers for research sessions."""

from __future__ import annotations

from collections import defaultdict

from brain.autotune.schemas import LaneHealth, LaneSpec, ResearchSession, SchedulerDecision
from brain.autotune.store import AutotuneStore


class RoundRobinScheduler:
    name = "round_robin"

    def choose(
        self,
        *,
        session: ResearchSession,
        lanes: list[LaneSpec],
        store: AutotuneStore,
    ) -> SchedulerDecision:
        runs = store.list_runs(session_id=session.session_id, limit=500)
        counts: dict[str, int] = defaultdict(int)
        for run in runs:
            counts[run.lane] += 1
        ordered = sorted(lanes, key=lambda lane: (counts.get(lane.name, 0), lane.name))
        chosen = ordered[0]
        return SchedulerDecision(
            scheduler=self.name,
            lane=chosen.name,
            score=float(-counts.get(chosen.name, 0)),
            reasons=["fewest session attempts so far"],
            session_id=session.session_id,
        )


class PriorityScheduler:
    name = "priority"

    def choose(
        self,
        *,
        session: ResearchSession,
        lanes: list[LaneSpec],
        store: AutotuneStore,
    ) -> SchedulerDecision:
        best: SchedulerDecision | None = None
        for lane in lanes:
            decision = self._score_lane(session=session, lane=lane, store=store)
            if best is None or decision.score > best.score:
                best = decision
        assert best is not None
        return best

    def _score_lane(
        self, *, session: ResearchSession, lane: LaneSpec, store: AutotuneStore
    ) -> SchedulerDecision:
        runs = store.list_runs(lane=lane.name, limit=20)
        health = store.get_lane_health(lane.name) or LaneHealth(lane=lane.name)
        benchmark_counts = store.benchmark_case_counts(lane.name)
        recent_kept = [
            run for run in runs[:5] if run.status == "kept" and run.effective_primary_gain
        ]
        improvement_slope = sum(float(run.effective_primary_gain or 0.0) for run in recent_kept)
        crash_penalty = health.failure_streak * 2.0
        failure_penalty = health.recent_failure_rate * 3.0
        benchmark_gap_bonus = 1.0 if not benchmark_counts.get("recent_failures") else 0.0
        unexplored_ideas = len(store.list_ideas(lane=lane.name, status="proposed", limit=10))
        unexplored_mutation_bonus = min(unexplored_ideas, 5) * 0.25
        regression_bonus = 1.5 if health.status == "invalidated" else 0.0
        pin_bonus = 3.0 if lane.name in session.pinned_lanes else 0.0
        deprioritize_penalty = 3.0 if lane.name in session.deprioritized_lanes else 0.0
        remaining_budget = session.lane_budgets.get(lane.name, lane.budget.max_attempts)
        score = (
            lane.priority
            + regression_bonus
            + benchmark_gap_bonus
            + unexplored_mutation_bonus
            + improvement_slope
            + pin_bonus
            - crash_penalty
            - failure_penalty
            - deprioritize_penalty
        )
        reasons = [
            f"lane_priority={lane.priority:.2f}",
            f"improvement_slope={improvement_slope:.3f}",
            f"benchmark_gap_bonus={benchmark_gap_bonus:.2f}",
            f"unexplored_mutation_bonus={unexplored_mutation_bonus:.2f}",
            f"crash_penalty={crash_penalty:.2f}",
            f"recent_failure_penalty={failure_penalty:.2f}",
            f"remaining_budget={remaining_budget}",
        ]
        if remaining_budget <= 0:
            score -= 100.0
            reasons.append("budget_exhausted")
        return SchedulerDecision(
            scheduler=self.name,
            lane=lane.name,
            score=round(score, 6),
            reasons=reasons,
            session_id=session.session_id,
        )


def scheduler_for(name: str):
    if name == "round_robin":
        return RoundRobinScheduler()
    return PriorityScheduler()
