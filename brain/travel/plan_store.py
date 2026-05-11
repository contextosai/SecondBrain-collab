"""SQLite-backed store for travel plans."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.db import get_connection
from brain.state.event_log import EventLog
from brain.travel.models import TravelPlan, TravelPlanComponent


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


def _components_from_json(payload: Any) -> list[TravelPlanComponent]:
    raw = _json_loads_list(payload)
    components = []
    for item in raw:
        if isinstance(item, dict):
            components.append(
                TravelPlanComponent(
                    component_type=item.get("component_type", ""),
                    provider=item.get("provider", ""),
                    details=item.get("details", {}),
                    cost=float(item.get("cost", 0.0)),
                    currency=item.get("currency", "INR"),
                )
            )
    return components


def _plan_from_row(row: sqlite3.Row) -> TravelPlan:
    return TravelPlan(
        plan_id=str(row["plan_id"]),
        goal_id=str(row["goal_id"]),
        plan_version=int(row["plan_version"]),
        status=str(row["status"]),
        total_cost=float(row["total_cost"]),
        currency=str(row["currency"]),
        components=_components_from_json(row["components_json"]),
        scores=_json_loads_dict(row["scores_json"]),
        risks=_json_loads_dict(row["risks_json"]),
        metadata=_json_loads_dict(row["metadata_json"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


_PLAN_SELECT = """
    plan_id, goal_id, plan_version, status, total_cost, currency,
    components_json, scores_json, risks_json, metadata_json,
    created_at, updated_at
"""


class TravelPlanStore:
    """CRUD operations for travel plans."""

    def __init__(self, db_path: Path, *, event_log: EventLog | None = None):
        self.db_path = resolve_db_path(db_path, StateDatabase.TRAVEL)
        self.event_log = event_log

    def add(self, plan: TravelPlan) -> TravelPlan:
        now = _utc_now()
        plan_id = plan.plan_id or f"plan_{uuid4().hex}"
        components_data = [c.to_dict() for c in plan.components]
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO travel_plans (
                    plan_id, goal_id, plan_version, status, total_cost, currency,
                    components_json, scores_json, risks_json, metadata_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    plan_id,
                    plan.goal_id,
                    plan.plan_version,
                    plan.status,
                    plan.total_cost,
                    plan.currency,
                    _json_dumps(components_data),
                    _json_dumps(plan.scores),
                    _json_dumps(plan.risks),
                    _json_dumps(plan.metadata),
                    plan.created_at or now,
                    now,
                ),
            )
        stored = self.get(plan_id)
        if stored is None:
            raise RuntimeError("Failed to add travel plan")
        self._audit(
            "add_plan",
            plan_id=stored.plan_id,
            goal_id=stored.goal_id,
            before=None,
            after=stored.to_dict(),
        )
        return stored

    def get(self, plan_id: str) -> TravelPlan | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                f"SELECT {_PLAN_SELECT} FROM travel_plans WHERE plan_id = ? LIMIT 1",
                (plan_id,),
            ).fetchone()
        return _plan_from_row(row) if row else None

    def list_by_goal(
        self,
        goal_id: str,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[TravelPlan]:
        clauses: list[str] = ["goal_id = ?"]
        params: list[Any] = [goal_id]
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}"
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT {_PLAN_SELECT} FROM travel_plans
                {where}
                ORDER BY total_cost ASC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [_plan_from_row(r) for r in rows]

    def update_status(self, plan_id: str, new_status: str) -> TravelPlan:
        current = self.get(plan_id)
        if current is None:
            raise ValueError(f"Plan not found: {plan_id}")
        now = _utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                "UPDATE travel_plans SET status = ?, updated_at = ? WHERE plan_id = ?",
                (new_status, now, plan_id),
            )
        updated = self.get(plan_id)
        if updated is None:
            raise RuntimeError("Failed to update plan")
        self._audit(
            "update_status",
            plan_id=plan_id,
            goal_id=current.goal_id,
            before=current.to_dict(),
            after=updated.to_dict(),
        )
        return updated

    def update_risks(
        self, plan_id: str, risks: dict[str, Any], scores: dict[str, Any] | None = None
    ) -> TravelPlan:
        current = self.get(plan_id)
        if current is None:
            raise ValueError(f"Plan not found: {plan_id}")
        now = _utc_now()
        sets = ["risks_json = ?", "updated_at = ?"]
        params: list[Any] = [_json_dumps(risks), now]
        if scores is not None:
            sets.append("scores_json = ?")
            params.append(_json_dumps(scores))
        params.append(plan_id)
        with get_connection(self.db_path) as conn:
            conn.execute(
                f"UPDATE travel_plans SET {', '.join(sets)} WHERE plan_id = ?",
                tuple(params),
            )
        updated = self.get(plan_id)
        if updated is None:
            raise RuntimeError("Failed to update plan risks")
        return updated

    def _audit(
        self,
        action: str,
        *,
        plan_id: str,
        goal_id: str,
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
    ) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type="travel_plan_mutation",
            actor="system",
            inputs={"action": action, "plan_id": plan_id, "goal_id": goal_id},
            outputs={"before": before, "after": after},
            status="completed",
            trace_id=f"travel:{action}:{plan_id}",
            metadata={"source": "TravelPlanStore"},
        )
