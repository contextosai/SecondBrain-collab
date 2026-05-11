"""Workflow-native recurring automation definitions and task materialization."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from brain.automation_tokens import generate_automation_invoke_token
from brain.automations.schedules import (
    is_valid_schedule as _is_valid_schedule,
)
from brain.automations.schedules import (
    next_schedule_time as _next_schedule_time,
)
from brain.automations.schedules import (
    parse_ts as _parse_ts,
)
from brain.automations.schedules import (
    utc_iso as _utc_iso,
)
from brain.automations.schedules import (
    utc_now as _utc_now,
)
from brain.projects.store import ProjectStore


@dataclass(frozen=True)
class WorkflowAutomationRecord:
    automation_id: str
    name: str
    prompt: str
    schedule: str
    status: str
    task_priority: str
    project_id: str | None = None
    invoke_token_sha256: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    last_run_at: str | None = None
    next_run_at: str | None = None
    last_task_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "automation_id": self.automation_id,
            "name": self.name,
            "prompt": self.prompt,
            "schedule": self.schedule,
            "status": self.status,
            "task_priority": self.task_priority,
            "project_id": self.project_id,
            "invoke_token_configured": bool(self.invoke_token_sha256),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_run_at": self.last_run_at,
            "next_run_at": self.next_run_at,
            "last_task_id": self.last_task_id,
        }


class WorkflowAutomationStore:
    """Persist recurring workflow automations in the local state directory."""

    def __init__(self, state_dir: Path):
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / "workflow_automations.json"

    def list(
        self, *, status: str | None = None, limit: int = 200
    ) -> list[WorkflowAutomationRecord]:
        rows = [self._to_record(item) for item in self._load_rows()]
        if status:
            rows = [row for row in rows if row.status == status]
        rows.sort(
            key=lambda row: ((row.next_run_at or "9999"), row.name.lower(), row.automation_id)
        )
        return rows[: max(1, int(limit))]

    def get(self, automation_id: str) -> WorkflowAutomationRecord | None:
        for row in self._load_rows():
            if str(row.get("automation_id") or "") == automation_id:
                return self._to_record(row)
        return None

    def create(
        self,
        *,
        name: str,
        prompt: str,
        schedule: str,
        status: str = "active",
        task_priority: str = "medium",
        project_id: str | None = None,
        generate_invoke_token: bool = False,
    ) -> tuple[WorkflowAutomationRecord, str | None]:
        self._validate_schedule(schedule)
        status = self._normalize_status(status)
        now = _utc_now()
        invoke_plain: str | None = None
        invoke_digest: str | None = None
        if generate_invoke_token:
            invoke_plain, invoke_digest = generate_automation_invoke_token()
        row = {
            "automation_id": f"wfa_{uuid.uuid4().hex[:12]}",
            "name": name.strip(),
            "prompt": prompt.strip(),
            "schedule": schedule.strip(),
            "status": status,
            "task_priority": task_priority.strip() or "medium",
            "project_id": project_id,
            "invoke_token_sha256": invoke_digest,
            "created_at": _utc_iso(now),
            "updated_at": _utc_iso(now),
            "last_run_at": None,
            "next_run_at": _utc_iso(_next_schedule_time(schedule, after=now))
            if status == "active"
            else None,
            "last_task_id": None,
        }
        rows = self._load_rows()
        rows.append(row)
        self._write_rows(rows)
        return self._to_record(row), invoke_plain

    def rotate_invoke_token(self, automation_id: str) -> tuple[WorkflowAutomationRecord, str]:
        plain, digest = generate_automation_invoke_token()
        rows = self._load_rows()
        now = _utc_now()
        for row in rows:
            if str(row.get("automation_id") or "") != automation_id:
                continue
            row["invoke_token_sha256"] = digest
            row["updated_at"] = _utc_iso(now)
            self._write_rows(rows)
            return self._to_record(row), plain
        raise ValueError(f"Workflow automation not found: {automation_id}")

    def clear_invoke_token(self, automation_id: str) -> WorkflowAutomationRecord:
        rows = self._load_rows()
        now = _utc_now()
        for row in rows:
            if str(row.get("automation_id") or "") != automation_id:
                continue
            row["invoke_token_sha256"] = None
            row["updated_at"] = _utc_iso(now)
            self._write_rows(rows)
            return self._to_record(row)
        raise ValueError(f"Workflow automation not found: {automation_id}")

    def set_status(self, automation_id: str, status: str) -> WorkflowAutomationRecord:
        normalized = self._normalize_status(status)
        rows = self._load_rows()
        now = _utc_now()
        for row in rows:
            if str(row.get("automation_id") or "") != automation_id:
                continue
            row["status"] = normalized
            row["updated_at"] = _utc_iso(now)
            row["next_run_at"] = (
                _utc_iso(_next_schedule_time(str(row.get("schedule") or ""), after=now))
                if normalized == "active"
                else None
            )
            self._write_rows(rows)
            return self._to_record(row)
        raise ValueError(f"Workflow automation not found: {automation_id}")

    def delete(self, automation_id: str) -> dict[str, Any]:
        rows = self._load_rows()
        kept = [row for row in rows if str(row.get("automation_id") or "") != automation_id]
        if len(kept) == len(rows):
            raise ValueError(f"Workflow automation not found: {automation_id}")
        self._write_rows(kept)
        return {"ok": True, "automation_id": automation_id, "deleted": True}

    def due(
        self,
        *,
        as_of: str | None = None,
        limit: int = 50,
    ) -> list[WorkflowAutomationRecord]:
        cutoff = _parse_ts(as_of) or _utc_now()
        rows: list[WorkflowAutomationRecord] = []
        for row in self.list(status="active", limit=max(1, int(limit)) * 4):
            next_run_at = _parse_ts(row.next_run_at)
            if next_run_at is None:
                continue
            if next_run_at <= cutoff:
                rows.append(row)
            if len(rows) >= max(1, int(limit)):
                break
        return rows

    def preview_run(
        self,
        automation_id: str,
        *,
        as_of: str | None = None,
        message: str | None = None,
    ) -> dict[str, Any]:
        record = self.get(automation_id)
        if record is None:
            raise ValueError(f"Workflow automation not found: {automation_id}")
        run_at = _parse_ts(as_of) or _utc_now()
        next_run = _next_schedule_time(record.schedule, after=run_at)
        desc = record.prompt
        if message and message.strip():
            desc = f"{record.prompt.rstrip()}\n\n---\nTrigger context:\n{message.strip()}"
        return {
            "automation_id": record.automation_id,
            "name": record.name,
            "run_at": _utc_iso(run_at),
            "task_preview": {
                "title": record.name,
                "description": desc,
                "priority": record.task_priority,
                "project_id": record.project_id,
                "due_date": _utc_iso(run_at),
            },
            "next_run_at": _utc_iso(next_run),
        }

    def run(
        self,
        automation_id: str,
        *,
        project_store: ProjectStore,
        as_of: str | None = None,
        message: str | None = None,
    ) -> dict[str, Any]:
        record = self.get(automation_id)
        if record is None:
            raise ValueError(f"Workflow automation not found: {automation_id}")
        run_at = _parse_ts(as_of) or _utc_now()
        description = record.prompt
        if message and message.strip():
            description = f"{record.prompt.rstrip()}\n\n---\nTrigger context:\n{message.strip()}"
        task = project_store.create_task(
            title=record.name,
            description=description,
            priority=record.task_priority,
            due_date=_utc_iso(run_at),
            project_id=record.project_id,
        )
        rows = self._load_rows()
        for row in rows:
            if str(row.get("automation_id") or "") != automation_id:
                continue
            row["last_run_at"] = _utc_iso(run_at)
            row["last_task_id"] = task.task_id
            row["updated_at"] = _utc_iso(run_at)
            row["next_run_at"] = _utc_iso(
                _next_schedule_time(str(row.get("schedule") or ""), after=run_at)
            )
            self._write_rows(rows)
            updated = self._to_record(row)
            return {
                "ok": True,
                "automation": updated.to_dict(),
                "task": task.model_dump(mode="json"),
            }
        raise ValueError(f"Workflow automation not found: {automation_id}")

    def run_due(
        self,
        *,
        project_store: ProjectStore,
        as_of: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        due_rows = self.due(as_of=as_of, limit=limit)
        results = [
            self.run(row.automation_id, project_store=project_store, as_of=as_of)
            for row in due_rows
        ]
        return {
            "count": len(results),
            "due_only": True,
            "runs": results,
        }

    def _load_rows(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        rows = payload.get("automations") if isinstance(payload, dict) else None
        return list(rows) if isinstance(rows, list) else []

    def _write_rows(self, rows: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"automations": rows}
        self.path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=True, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    @staticmethod
    def _normalize_status(value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"active", "paused"}:
            raise ValueError("status must be 'active' or 'paused'")
        return normalized

    @staticmethod
    def _validate_schedule(schedule: str) -> None:
        value = schedule.strip()
        if not value:
            raise ValueError("schedule is required")
        if not _is_valid_schedule(value):
            raise ValueError(
                "schedule must use 'interval:<seconds>' or 'cron:<5-field-crontab>' syntax"
            )

    @staticmethod
    def _to_record(row: dict[str, Any]) -> WorkflowAutomationRecord:
        it = row.get("invoke_token_sha256")
        return WorkflowAutomationRecord(
            automation_id=str(row.get("automation_id") or ""),
            name=str(row.get("name") or ""),
            prompt=str(row.get("prompt") or ""),
            schedule=str(row.get("schedule") or ""),
            status=str(row.get("status") or "active"),
            task_priority=str(row.get("task_priority") or "medium"),
            project_id=str(row.get("project_id")) if row.get("project_id") is not None else None,
            invoke_token_sha256=str(it) if it else None,
            created_at=str(row.get("created_at")) if row.get("created_at") else None,
            updated_at=str(row.get("updated_at")) if row.get("updated_at") else None,
            last_run_at=str(row.get("last_run_at")) if row.get("last_run_at") else None,
            next_run_at=str(row.get("next_run_at")) if row.get("next_run_at") else None,
            last_task_id=str(row.get("last_task_id")) if row.get("last_task_id") else None,
        )


__all__ = ["WorkflowAutomationRecord", "WorkflowAutomationStore"]
