"""Research session orchestration for multi-lane autotune."""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone

from brain.autotune.registry import LaneRegistry
from brain.autotune.scheduler import scheduler_for
from brain.autotune.schemas import ResearchSession
from brain.autotune.store import AutotuneStore


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class SessionManager:
    """Create, persist, and execute named research sessions."""

    def __init__(self, *, store: AutotuneStore, registry: LaneRegistry):
        self.store = store
        self.registry = registry

    def create(
        self,
        *,
        title: str,
        lanes: list[str],
        objective: str | None = None,
        scheduler: str = "priority",
        max_duration_sec: int = 1800,
        max_total_runs: int = 10,
        notes: str | None = None,
        pack: str = "smoke",
        max_parallel: int = 1,
    ) -> ResearchSession:
        session = ResearchSession(
            session_id=f"session-{uuid.uuid4().hex[:10]}",
            title=title,
            objective=objective,
            lanes=lanes,
            scheduler=scheduler,
            max_duration_sec=max_duration_sec,
            max_total_runs=max_total_runs,
            notes=notes,
            pack=pack,
            max_parallel=max_parallel,
            lane_budgets={lane: self.registry.get(lane).budget.max_attempts for lane in lanes},
        )
        return self.store.save_session(session)

    def run(self, *, session_id: str, runner: object, dry_run: bool = False) -> ResearchSession:
        session = self.store.get_session(session_id)
        if session is None:
            raise KeyError(f"Unknown autotune session: {session_id}")
        scheduler = scheduler_for(session.scheduler)
        lanes = [self.registry.get(name) for name in session.lanes]
        started = time.perf_counter()
        session = session.model_copy(
            update={"status": "running", "started_at": session.started_at or _utc_now()}
        )
        self.store.save_session(session)
        completed_runs = len(self.store.list_runs(session_id=session_id, limit=5000))
        last_decision = None

        while (
            completed_runs < session.max_total_runs
            and (time.perf_counter() - started) < session.max_duration_sec
        ):
            decision = scheduler.choose(session=session, lanes=lanes, store=self.store)
            if session.lane_budgets.get(decision.lane, 0) <= 0:
                break
            last_decision = decision
            batch = runner.run(
                lane=decision.lane,
                attempts_override=1,
                dry_run=dry_run,
                resume=True,
                idea=None,
                parallel_override=min(
                    session.max_parallel, self.registry.get(decision.lane).max_parallel_workers
                ),
                pack=session.pack,
                session_id=session_id,
            )
            completed_runs += batch.attempts_completed
            updated_budget = dict(session.lane_budgets)
            updated_budget[decision.lane] = max(
                updated_budget.get(decision.lane, 1) - batch.attempts_completed, 0
            )
            session = session.model_copy(update={"lane_budgets": updated_budget})
            self.store.save_session(session)
            if batch.attempts_completed == 0:
                break

        summary = f"completed_runs={completed_runs}"
        if last_decision is not None:
            summary += f" last_lane={last_decision.lane} score={last_decision.score:.3f}"
        session = session.model_copy(
            update={
                "status": "completed",
                "finished_at": _utc_now(),
                "summary": summary,
            }
        )
        return self.store.save_session(session)
