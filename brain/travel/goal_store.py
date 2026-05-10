"""SQLite-backed store for travel goals, events, and preferences."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.state.db import get_connection
from brain.state.event_log import EventLog
from brain.db.topology import StateDatabase, resolve_db_path
from brain.travel.models import TravelEvent, TravelGoal, TravelPreference


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=True)


def _json_loads_dict(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, str) or not payload:
        return {}
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _json_loads_list(payload: Any) -> list[Any]:
    if not isinstance(payload, str) or not payload:
        return []
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


def _goal_from_row(row: sqlite3.Row) -> TravelGoal:
    return TravelGoal(
        goal_id=str(row["goal_id"]),
        user_id=str(row["user_id"]),
        goal_type=str(row["goal_type"]),
        status=str(row["status"]),
        destination=str(row["destination"]),
        origin=str(row["origin"]),
        date_start=str(row["date_start"]),
        date_end=str(row["date_end"]),
        budget_amount=float(row["budget_amount"]),
        budget_currency=str(row["budget_currency"]),
        preferences=_json_loads_dict(row["preferences_json"]),
        risk_profile=_json_loads_dict(row["risk_profile_json"]),
        constraints=_json_loads_dict(row["constraints_json"]),
        metadata=_json_loads_dict(row["metadata_json"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _event_from_row(row: sqlite3.Row) -> TravelEvent:
    return TravelEvent(
        event_id=str(row["event_id"]),
        goal_id=str(row["goal_id"]),
        user_id=str(row["user_id"]),
        event_type=str(row["event_type"]),
        payload=_json_loads_dict(row["payload_json"]),
        created_at=row["created_at"],
    )


def _pref_from_row(row: sqlite3.Row) -> TravelPreference:
    return TravelPreference(
        pref_id=str(row["pref_id"]),
        user_id=str(row["user_id"]),
        category=str(row["category"]),
        key=str(row["key"]),
        value=str(row["value"]),
        confidence=float(row["confidence"]),
        source_type=str(row["source_type"]),
        source_goal_ids=[str(v) for v in _json_loads_list(row["source_goal_ids_json"])],
        metadata=_json_loads_dict(row["metadata_json"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        last_used_at=str(row["last_used_at"]),
    )


_GOAL_SELECT = """
    goal_id, user_id, goal_type, status, destination, origin,
    date_start, date_end, budget_amount, budget_currency,
    preferences_json, risk_profile_json, constraints_json, metadata_json,
    created_at, updated_at
"""

_EVENT_SELECT = """
    event_id, goal_id, user_id, event_type, payload_json, created_at
"""

_PREF_SELECT = """
    pref_id, user_id, category, key, value, confidence, source_type,
    source_goal_ids_json, metadata_json, created_at, updated_at, last_used_at
"""


class TravelGoalStore:
    """CRUD operations for travel goals, events, and preferences."""

    def __init__(self, db_path: Path, *, event_log: EventLog | None = None):
        self.db_path = resolve_db_path(db_path, StateDatabase.TRAVEL)
        self.event_log = event_log

    # ── Goals ──────────────────────────────────────────────────────────

    def add_goal(self, goal: TravelGoal) -> TravelGoal:
        now = _utc_now()
        goal_id = goal.goal_id or f"goal_{uuid4().hex}"
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO travel_goals (
                    goal_id, user_id, goal_type, status, destination, origin,
                    date_start, date_end, budget_amount, budget_currency,
                    preferences_json, risk_profile_json, constraints_json, metadata_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    goal_id,
                    goal.user_id,
                    goal.goal_type,
                    goal.status,
                    goal.destination,
                    goal.origin,
                    goal.date_start,
                    goal.date_end,
                    goal.budget_amount,
                    goal.budget_currency,
                    _json_dumps(goal.preferences),
                    _json_dumps(goal.risk_profile),
                    _json_dumps(goal.constraints),
                    _json_dumps(goal.metadata),
                    goal.created_at or now,
                    now,
                ),
            )
        stored = self.get_goal(goal_id)
        if stored is None:
            raise RuntimeError("Failed to add travel goal")
        self._audit("add_goal", goal_id=stored.goal_id, before=None, after=stored.to_dict())
        return stored

    def get_goal(self, goal_id: str) -> TravelGoal | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                f"SELECT {_GOAL_SELECT} FROM travel_goals WHERE goal_id = ? LIMIT 1",
                (goal_id,),
            ).fetchone()
        return _goal_from_row(row) if row else None

    def list_goals(
        self,
        *,
        status: str | None = None,
        user_id: str = "default",
        limit: int = 100,
    ) -> list[TravelGoal]:
        clauses: list[str] = ["user_id = ?"]
        params: list[Any] = [user_id]
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}"
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT {_GOAL_SELECT} FROM travel_goals
                {where}
                ORDER BY created_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [_goal_from_row(r) for r in rows]

    def update_goal_status(self, goal_id: str, new_status: str) -> TravelGoal:
        current = self.get_goal(goal_id)
        if current is None:
            raise ValueError(f"Goal not found: {goal_id}")
        now = _utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                "UPDATE travel_goals SET status = ?, updated_at = ? WHERE goal_id = ?",
                (new_status, now, goal_id),
            )
        updated = self.get_goal(goal_id)
        if updated is None:
            raise RuntimeError("Failed to update goal")
        self._audit(
            "update_status", goal_id=goal_id, before=current.to_dict(), after=updated.to_dict()
        )
        return updated

    # ── Events ─────────────────────────────────────────────────────────

    def append_event(self, event: TravelEvent) -> TravelEvent:
        now = _utc_now()
        event_id = event.event_id or f"tevt_{uuid4().hex}"
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO travel_events (
                    event_id, goal_id, user_id, event_type, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    event.goal_id,
                    event.user_id,
                    event.event_type,
                    _json_dumps(event.payload),
                    event.created_at or now,
                ),
            )
        stored = self.get_event(event_id)
        if stored is None:
            raise RuntimeError("Failed to append event")
        return stored

    def get_event(self, event_id: str) -> TravelEvent | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                f"SELECT {_EVENT_SELECT} FROM travel_events WHERE event_id = ? LIMIT 1",
                (event_id,),
            ).fetchone()
        return _event_from_row(row) if row else None

    def list_events(
        self,
        goal_id: str,
        *,
        event_type: str | None = None,
        limit: int = 200,
    ) -> list[TravelEvent]:
        clauses: list[str] = ["goal_id = ?"]
        params: list[Any] = [goal_id]
        if event_type:
            clauses.append("event_type = ?")
            params.append(event_type)
        where = f"WHERE {' AND '.join(clauses)}"
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT {_EVENT_SELECT} FROM travel_events
                {where}
                ORDER BY created_at ASC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [_event_from_row(r) for r in rows]

    # ── Preferences ────────────────────────────────────────────────────

    def upsert_preference(self, pref: TravelPreference) -> TravelPreference:
        now = _utc_now()
        pref_id = pref.pref_id or f"pref_{uuid4().hex}"
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO travel_preferences (
                    pref_id, user_id, category, key, value, confidence, source_type,
                    source_goal_ids_json, metadata_json, created_at, updated_at, last_used_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, category, key) DO UPDATE SET
                    value=excluded.value,
                    confidence=excluded.confidence,
                    source_type=excluded.source_type,
                    source_goal_ids_json=excluded.source_goal_ids_json,
                    metadata_json=excluded.metadata_json,
                    updated_at=excluded.updated_at,
                    last_used_at=excluded.last_used_at
                """,
                (
                    pref_id,
                    pref.user_id,
                    pref.category,
                    pref.key,
                    pref.value,
                    pref.confidence,
                    pref.source_type,
                    _json_dumps(pref.source_goal_ids),
                    _json_dumps(pref.metadata),
                    pref.created_at or now,
                    now,
                    pref.last_used_at or now,
                ),
            )
        stored = self.get_preference(pref.user_id, pref.category, pref.key)
        if stored is None:
            raise RuntimeError("Failed to upsert preference")
        return stored

    def get_preference(self, user_id: str, category: str, key: str) -> TravelPreference | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                f"""
                SELECT {_PREF_SELECT} FROM travel_preferences
                WHERE user_id = ? AND category = ? AND key = ?
                LIMIT 1
                """,
                (user_id, category, key),
            ).fetchone()
        return _pref_from_row(row) if row else None

    def list_preferences(
        self,
        *,
        user_id: str = "default",
        category: str | None = None,
        limit: int = 100,
    ) -> list[TravelPreference]:
        clauses: list[str] = ["user_id = ?"]
        params: list[Any] = [user_id]
        if category:
            clauses.append("category = ?")
            params.append(category)
        where = f"WHERE {' AND '.join(clauses)}"
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT {_PREF_SELECT} FROM travel_preferences
                {where}
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [_pref_from_row(r) for r in rows]

    # ── Audit ──────────────────────────────────────────────────────────

    def _audit(
        self,
        action: str,
        *,
        goal_id: str,
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
    ) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type="travel_goal_mutation",
            actor="system",
            inputs={"action": action, "goal_id": goal_id},
            outputs={"before": before, "after": after},
            status="completed",
            trace_id=f"travel:{action}:{goal_id}",
            metadata={"source": "TravelGoalStore"},
        )
