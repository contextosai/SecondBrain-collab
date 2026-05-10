"""Sankalpa layer — goal registry with alignment scoring."""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Impression, Impulse, LayerID
from brain.antahkarana.db import get_connection
from brain.antahkarana.sankalpa.models import Goal

log = logging.getLogger(__name__)


class GoalRegistry:
    """Persistent goal registry (LayerHandler)."""

    layer_id = LayerID.SANKALPA

    def __init__(self, db_path: Path | str, config: AntahkaranaConfig) -> None:
        self._db_path = str(db_path)
        self._config = config

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _conn(self):
        """Return a WAL-mode connection context manager."""
        return get_connection(self._db_path)

    def _row_to_goal(self, row: sqlite3.Row) -> Goal:
        criteria_raw = row["success_criteria_json"]
        criteria = json.loads(criteria_raw) if criteria_raw else []

        projects_raw = row["related_projects_json"]
        projects = json.loads(projects_raw) if projects_raw else []

        return Goal(
            id=row["id"],
            title=row["title"],
            parent_id=row["parent_id"],
            status=row["status"] or "active",
            priority=row["priority"] if row["priority"] is not None else 0.5,
            deadline=row["deadline"],
            success_criteria=criteria,
            progress=row["progress"] if row["progress"] is not None else 0.0,
            related_projects=projects,
            created_at=datetime.fromisoformat(row["created_at"])
            if row["created_at"]
            else datetime.now(timezone.utc),
            updated_at=datetime.fromisoformat(row["updated_at"])
            if row["updated_at"]
            else datetime.now(timezone.utc),
        )

    # ------------------------------------------------------------------
    # public API
    # ------------------------------------------------------------------

    def add(self, goal: Goal) -> None:
        """Insert a goal into the sankalpa_goals table."""
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO sankalpa_goals
                   (id, title, parent_id, status, priority, deadline,
                    success_criteria_json, progress, related_projects_json,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    goal.id,
                    goal.title,
                    goal.parent_id,
                    goal.status,
                    goal.priority,
                    goal.deadline,
                    json.dumps(goal.success_criteria),
                    goal.progress,
                    json.dumps(goal.related_projects),
                    goal.created_at.isoformat(),
                    goal.updated_at.isoformat(),
                ),
            )
            conn.commit()

    def get(self, goal_id: str) -> Goal | None:
        """Retrieve a goal by ID."""
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM sankalpa_goals WHERE id = ?", (goal_id,)).fetchone()
            return self._row_to_goal(row) if row else None

    def active_goals(self) -> list[Goal]:
        """Return all goals with status='active'."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM sankalpa_goals WHERE status = 'active' ORDER BY priority DESC",
            ).fetchall()
            return [self._row_to_goal(r) for r in rows]

    def update_progress(self, goal_id: str, progress: float) -> None:
        """Update the progress of a goal."""
        with self._conn() as conn:
            conn.execute(
                "UPDATE sankalpa_goals SET progress = ?, updated_at = ? WHERE id = ?",
                (progress, datetime.now(timezone.utc).isoformat(), goal_id),
            )
            conn.commit()

    def update_status(self, goal_id: str, status: str) -> None:
        """Update the status of a goal."""
        with self._conn() as conn:
            conn.execute(
                "UPDATE sankalpa_goals SET status = ?, updated_at = ? WHERE id = ?",
                (status, datetime.now(timezone.utc).isoformat(), goal_id),
            )
            conn.commit()

    def goal_alignment(self, content: str) -> float:
        """Compute keyword overlap between content and active goals.

        Returns a float in [0, 1] representing alignment strength.
        """
        goals = self.active_goals()
        if not goals:
            return 0.0

        content_words = set(content.lower().split())
        if not content_words:
            return 0.0

        max_overlap = 0.0
        for goal in goals:
            # Collect keywords from title and success criteria
            goal_words: set[str] = set(goal.title.lower().split())
            for criterion in goal.success_criteria:
                goal_words.update(criterion.lower().split())

            if not goal_words:
                continue

            overlap = len(content_words & goal_words)
            # Normalize by the smaller set to get a meaningful ratio
            ratio = overlap / min(len(content_words), len(goal_words))
            if ratio > max_overlap:
                max_overlap = ratio

        return min(max_overlap, 1.0)

    # ------------------------------------------------------------------
    # LayerHandler protocol
    # ------------------------------------------------------------------

    def handle(self, impulse: Impulse, ctx: Any) -> Impression:
        """Enrich impulse with goal alignment score."""
        content = impulse.payload.get("content", "")
        if not content:
            # Try to build content from other payload fields
            content = " ".join(str(v) for v in impulse.payload.values() if isinstance(v, str))

        alignment = self.goal_alignment(content)
        log.debug("sankalpa: alignment=%.2f for impulse %s", alignment, impulse.impulse_id)

        return Impression(
            impulse_id=impulse.impulse_id,
            layer=self.layer_id,
            outcome="accepted",
            residue={"goal_alignment": alignment},
            confidence=alignment,
        )

    def health(self) -> dict[str, Any]:
        """Return health/status information."""
        with self._conn() as conn:
            total = conn.execute("SELECT COUNT(*) FROM sankalpa_goals").fetchone()[0]
            active = conn.execute(
                "SELECT COUNT(*) FROM sankalpa_goals WHERE status = 'active'"
            ).fetchone()[0]
            completed = conn.execute(
                "SELECT COUNT(*) FROM sankalpa_goals WHERE status = 'completed'"
            ).fetchone()[0]
            return {
                "layer": self.layer_id.value,
                "total_goals": total,
                "active_goals": active,
                "completed_goals": completed,
                "enabled": self._config.sankalpa_enabled,
            }
