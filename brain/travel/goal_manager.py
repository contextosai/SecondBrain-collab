"""Goal state machine and lifecycle management for travel goals."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from brain.state.event_log import EventLog
from brain.travel.goal_store import TravelGoalStore
from brain.travel.models import TravelEvent, TravelGoal, TravelPreference


class GoalStateMachine:
    """Validates travel goal state transitions."""

    VALID_TRANSITIONS: dict[str, list[str]] = {
        "planning": ["searching", "cancelled"],
        "searching": ["optimizing", "cancelled"],
        "optimizing": ["confirming", "cancelled"],
        "confirming": ["booked", "cancelled"],
        "booked": ["monitoring", "cancelled"],
        "monitoring": ["completed", "cancelled"],
    }

    TERMINAL_STATES = {"completed", "cancelled"}

    @classmethod
    def can_transition(cls, from_status: str, to_status: str) -> bool:
        if from_status in cls.TERMINAL_STATES:
            return False
        allowed = cls.VALID_TRANSITIONS.get(from_status, [])
        return to_status in allowed

    @classmethod
    def validate_transition(cls, from_status: str, to_status: str) -> None:
        if not cls.can_transition(from_status, to_status):
            raise ValueError(
                f"Invalid transition: {from_status} -> {to_status}. "
                f"Allowed: {cls.VALID_TRANSITIONS.get(from_status, [])}"
            )


class TravelGoalManager:
    """High-level API for travel goal lifecycle management."""

    def __init__(
        self,
        db_path: Path,
        *,
        event_log: EventLog | None = None,
    ):
        self.store = TravelGoalStore(db_path, event_log=event_log)
        self.event_log = event_log

    def create_goal(
        self,
        destination: str,
        *,
        origin: str = "",
        date_start: str = "",
        date_end: str = "",
        budget_amount: float = 0.0,
        budget_currency: str = "INR",
        preferences: dict[str, Any] | None = None,
        constraints: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        user_id: str = "default",
    ) -> TravelGoal:
        goal = TravelGoal(
            goal_id="",
            destination=destination,
            status="planning",
            origin=origin,
            date_start=date_start,
            date_end=date_end,
            budget_amount=budget_amount,
            budget_currency=budget_currency,
            preferences=preferences or {},
            constraints=constraints or {},
            metadata=metadata or {},
            user_id=user_id,
        )
        stored = self.store.add_goal(goal)
        self.store.append_event(
            TravelEvent(
                event_id="",
                goal_id=stored.goal_id,
                event_type="goal_created",
                user_id=user_id,
                payload={"destination": destination, "origin": origin, "budget": budget_amount},
            )
        )
        return stored

    def transition(self, goal_id: str, to_status: str, *, reason: str = "") -> TravelGoal:
        current = self.store.get_goal(goal_id)
        if current is None:
            raise ValueError(f"Goal not found: {goal_id}")
        GoalStateMachine.validate_transition(current.status, to_status)
        updated = self.store.update_goal_status(goal_id, to_status)
        self.store.append_event(
            TravelEvent(
                event_id="",
                goal_id=goal_id,
                event_type="status_changed",
                user_id=current.user_id,
                payload={
                    "from_status": current.status,
                    "to_status": to_status,
                    "reason": reason,
                },
            )
        )
        return updated

    def get_active_goals(self, *, user_id: str = "default") -> list[TravelGoal]:
        all_goals = self.store.list_goals(user_id=user_id)
        return [g for g in all_goals if g.status not in GoalStateMachine.TERMINAL_STATES]

    def get_goal(self, goal_id: str) -> TravelGoal | None:
        return self.store.get_goal(goal_id)

    def list_goals(
        self, *, status: str | None = None, user_id: str = "default"
    ) -> list[TravelGoal]:
        return self.store.list_goals(status=status, user_id=user_id)

    def get_events(self, goal_id: str) -> list[TravelEvent]:
        return self.store.list_events(goal_id)

    def extract_preferences_from_goal(self, goal_id: str) -> list[TravelPreference]:
        """Extract learned preferences from a completed goal's booking choices."""
        goal = self.store.get_goal(goal_id)
        if goal is None:
            raise ValueError(f"Goal not found: {goal_id}")

        learned: list[TravelPreference] = []
        prefs = goal.preferences
        for key, value in prefs.items():
            pref = TravelPreference(
                pref_id="",
                user_id=goal.user_id,
                category="general",
                key=key,
                value=str(value),
                confidence=0.7,
                source_type="learned",
                source_goal_ids=[goal_id],
            )
            stored = self.store.upsert_preference(pref)
            learned.append(stored)

        return learned
