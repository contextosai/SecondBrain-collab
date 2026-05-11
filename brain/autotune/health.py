"""Lane health, dependency invalidation, and circuit breaker logic."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from brain.autotune.schemas import CandidateRun, CircuitBreakerSpec, LaneHealth, LaneSpec
from brain.autotune.store import AutotuneStore


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class LaneHealthManager:
    """Track lane health and pause degraded lanes explicitly."""

    def __init__(self, store: AutotuneStore):
        self.store = store

    def record_run(self, *, spec: LaneSpec, run: CandidateRun) -> LaneHealth:
        health = self.store.get_lane_health(spec.name) or LaneHealth(lane=spec.name)
        total_runs = health.total_runs + 1
        total_failures = health.total_failures + (1 if run.status in {"failed", "timeout"} else 0)
        failure_streak = health.failure_streak + 1 if run.status in {"failed", "timeout"} else 0
        recent_runs = self.store.list_runs(lane=spec.name, limit=20)
        recent_failures = sum(1 for item in recent_runs if item.status in {"failed", "timeout"})
        recent_rate = recent_failures / max(len(recent_runs), 1)
        status = health.status
        paused_until = health.paused_until
        notes = [note for note in health.notes if note]
        breaker = spec.circuit_breaker or CircuitBreakerSpec()
        if failure_streak >= breaker.failure_threshold:
            status = "paused"
            paused_until = _utc_now() + timedelta(seconds=breaker.cooldown_sec)
            notes = [f"paused after {failure_streak} consecutive infra failures"]
        elif health.paused_until and health.paused_until > _utc_now():
            status = "paused"
            paused_until = health.paused_until
        elif health.status == "invalidated":
            status = "invalidated"
        elif recent_rate > 0.3:
            status = "degraded"
            notes = [f"recent failure rate {recent_rate:.2f}"]
        else:
            status = "healthy"
            paused_until = None
            notes = []
        updated = health.model_copy(
            update={
                "updated_at": _utc_now(),
                "status": status,
                "failure_streak": failure_streak,
                "recent_failure_rate": round(recent_rate, 6),
                "total_runs": total_runs,
                "total_failures": total_failures,
                "last_failure_class": run.failure_class
                if run.status in {"failed", "timeout"}
                else None,
                "paused_until": paused_until,
                "notes": notes,
                "active_worktrees": len(self.store.list_worktree_leases(active_only=True)),
                "benchmark_pressure": self.store.benchmark_pressure(spec.name),
                "atman_reflection": run.cognitive_summary.get("atman_reflection", {})
                if isinstance(run.cognitive_summary, dict)
                else {},
            }
        )
        return self.store.save_lane_health(updated)

    def ensure_runnable(self, spec: LaneSpec, *, ignore_pause: bool = False) -> None:
        health = self.store.get_lane_health(spec.name)
        if health is None:
            return
        if ignore_pause:
            return
        if health.status == "paused" and health.paused_until and health.paused_until > _utc_now():
            raise RuntimeError(
                f"lane {spec.name!r} is paused until {health.paused_until.isoformat()} due to repeated failures"  # noqa: E501
            )

    def invalidate_dependents(
        self, *, changed_lane: str, all_specs: list[LaneSpec]
    ) -> list[LaneHealth]:
        updated: list[LaneHealth] = []
        for spec in all_specs:
            if changed_lane not in set(spec.depends_on + spec.invalidated_by):
                continue
            health = self.store.get_lane_health(spec.name) or LaneHealth(lane=spec.name)
            next_health = health.model_copy(
                update={
                    "updated_at": _utc_now(),
                    "status": "invalidated",
                    "invalidated_by": sorted(set(health.invalidated_by + [changed_lane])),
                    "notes": [f"upstream lane {changed_lane} changed baseline"],
                    "benchmark_pressure": self.store.benchmark_pressure(spec.name),
                }
            )
            updated.append(self.store.save_lane_health(next_health))
        return updated
