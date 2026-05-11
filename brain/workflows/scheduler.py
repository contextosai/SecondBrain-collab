"""Scheduled task helpers owned by the workflow subsystem."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.db import WriteQueue, get_connection, get_write_queue


class Scheduler:
    """Manage scheduled tasks with persistence."""

    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.WORK)
        self._wq: WriteQueue | None = None

    @property
    def _write_queue(self) -> WriteQueue:
        if self._wq is None:
            self._wq = get_write_queue(self.db_path)
        return self._wq

    def get_due_tasks(self, as_of: Optional[str] = None) -> list[dict[str, Any]]:
        """Get tasks that are due (due_date <= as_of and status == pending)."""
        if as_of is None:
            as_of = datetime.now().isoformat()
        conn = get_connection(self.db_path)
        try:
            rows = conn.execute(
                "SELECT task_id, title, description, priority, due_date, recurrence, project_id "
                "FROM scheduled_tasks WHERE status = 'pending' AND due_date <= ? ORDER BY due_date",
                (as_of,),
            ).fetchall()
            return [
                {
                    "task_id": row[0],
                    "title": row[1],
                    "description": row[2],
                    "priority": row[3],
                    "due_date": row[4],
                    "recurrence": row[5],
                    "project_id": row[6],
                }
                for row in rows
            ]
        finally:
            conn.close()

    def complete_task(self, task_id: str) -> bool:
        self._write_queue.execute_sync(
            "UPDATE scheduled_tasks SET status = 'completed' WHERE task_id = ?",
            (task_id,),
        )
        return True

    def parse_relative_date(self, spec: str) -> str:
        """Parse relative date specs like '+1d', '+1w', '+2h'."""
        spec = spec.strip()
        if not spec.startswith("+"):
            return spec
        amount_str = spec[1:-1]
        unit = spec[-1].lower()
        try:
            amount = int(amount_str)
        except ValueError:
            return spec
        now = datetime.now()
        if unit == "d":
            target = now + timedelta(days=amount)
        elif unit == "w":
            target = now + timedelta(weeks=amount)
        elif unit == "h":
            target = now + timedelta(hours=amount)
        elif unit == "m":
            target = now + timedelta(minutes=amount)
        else:
            return spec
        return target.isoformat()
