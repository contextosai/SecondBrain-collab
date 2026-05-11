"""Recurring automations that launch durable background agent sessions."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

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
from brain.background_sessions.models import BackgroundSessionStartRequest
from brain.background_sessions.runtime import run_background_session_once, start_background_session
from brain.projects.store import ProjectStore
from brain.workflows import WorkflowRegistry

if TYPE_CHECKING:
    from brain.serve.services import ServeServices


def _normalize_engine(engine: str, runner_kind: str) -> tuple[str, str]:
    normalized_engine = str(engine or "native").strip().lower()
    normalized_runner = str(runner_kind or "").strip().lower()
    if normalized_engine not in {"native", "claude", "codex"}:
        raise ValueError("engine must be one of native, claude, codex")
    if normalized_engine in {"claude", "codex"}:
        if normalized_runner and normalized_runner != "bridge":
            raise ValueError("claude/codex automations must use runner_kind=bridge")
        return normalized_engine, "bridge"
    if normalized_runner not in {"", "chat", "agentic"}:
        raise ValueError("native automations must use runner_kind=chat or agentic")
    return normalized_engine, normalized_runner or "chat"


def _normalize_scout_kind(value: str) -> str:
    normalized = str(value or "scout").strip().lower().replace("-", "_")
    return normalized or "scout"


@dataclass(frozen=True)
class BackgroundSessionAutomationRecord:
    automation_id: str
    name: str
    prompt: str
    schedule: str
    status: str
    engine: str
    runner_kind: str
    scout_kind: str = "scout"
    cwd: str | None = None
    provider: str | None = None
    model: str | None = None
    web_mode: str = "auto"
    top_k: int = 8
    agent_profile: str | None = None
    permission_mode: str | None = None
    approval_mode: str | None = None
    think_level: str | None = None
    context_topic: str | None = None
    no_context: bool = False
    task_title: str | None = None
    task_description: str | None = None
    task_priority: str = "medium"
    project_id: str | None = None
    workflow_id: str | None = None
    workflow_inputs: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = None
    invoke_token_sha256: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    last_run_at: str | None = None
    next_run_at: str | None = None
    last_session_id: str | None = None
    last_task_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "automation_id": self.automation_id,
            "name": self.name,
            "prompt": self.prompt,
            "schedule": self.schedule,
            "status": self.status,
            "engine": self.engine,
            "runner_kind": self.runner_kind,
            "scout_kind": self.scout_kind,
            "cwd": self.cwd,
            "provider": self.provider,
            "model": self.model,
            "web_mode": self.web_mode,
            "top_k": self.top_k,
            "agent_profile": self.agent_profile,
            "permission_mode": self.permission_mode,
            "approval_mode": self.approval_mode,
            "think_level": self.think_level,
            "context_topic": self.context_topic,
            "no_context": self.no_context,
            "task_title": self.task_title,
            "task_description": self.task_description,
            "task_priority": self.task_priority,
            "project_id": self.project_id,
            "workflow_id": self.workflow_id,
            "workflow_inputs": self.workflow_inputs or {},
            "metadata": self.metadata or {},
            "invoke_token_configured": bool(self.invoke_token_sha256),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_run_at": self.last_run_at,
            "next_run_at": self.next_run_at,
            "last_session_id": self.last_session_id,
            "last_task_id": self.last_task_id,
        }


class BackgroundSessionAutomationStore:
    """Persist recurring background-agent session automations."""

    def __init__(self, state_dir: Path):
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / "background_session_automations.json"

    def list(
        self, *, status: str | None = None, limit: int = 200
    ) -> list[BackgroundSessionAutomationRecord]:
        rows = [self._to_record(item) for item in self._load_rows()]
        if status:
            rows = [row for row in rows if row.status == status]
        rows.sort(
            key=lambda row: ((row.next_run_at or "9999"), row.name.lower(), row.automation_id)
        )
        return rows[: max(1, int(limit))]

    def get(self, automation_id: str) -> BackgroundSessionAutomationRecord | None:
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
        engine: str = "native",
        runner_kind: str = "chat",
        scout_kind: str = "scout",
        cwd: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        web_mode: str = "auto",
        top_k: int = 8,
        agent_profile: str | None = None,
        permission_mode: str | None = None,
        approval_mode: str | None = None,
        think_level: str | None = None,
        context_topic: str | None = None,
        no_context: bool = False,
        task_title: str | None = None,
        task_description: str | None = None,
        task_priority: str = "medium",
        project_id: str | None = None,
        workflow_id: str | None = None,
        workflow_inputs: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        generate_invoke_token: bool = False,
    ) -> tuple[BackgroundSessionAutomationRecord, str | None]:
        normalized_engine, normalized_runner = _normalize_engine(engine, runner_kind)
        normalized_scout_kind = _normalize_scout_kind(scout_kind)
        if normalized_scout_kind == "sleep_time" and normalized_engine != "native":
            raise ValueError("sleep_time automations currently require engine=native")
        self._validate_schedule(schedule)
        normalized_status = self._normalize_status(status)
        if not prompt.strip():
            raise ValueError("prompt is required")
        now = _utc_now()
        invoke_plain: str | None = None
        invoke_digest: str | None = None
        if generate_invoke_token:
            invoke_plain, invoke_digest = generate_automation_invoke_token()
        row = {
            "automation_id": f"bga_{uuid.uuid4().hex[:12]}",
            "name": name.strip(),
            "prompt": prompt.strip(),
            "schedule": schedule.strip(),
            "status": normalized_status,
            "engine": normalized_engine,
            "runner_kind": normalized_runner,
            "scout_kind": normalized_scout_kind,
            "cwd": str(Path(cwd).resolve()) if cwd else None,
            "provider": (provider or "openai")
            if normalized_engine == "native"
            else normalized_engine,
            "model": model,
            "web_mode": web_mode,
            "top_k": max(1, int(top_k)),
            "agent_profile": agent_profile,
            "permission_mode": permission_mode,
            "approval_mode": approval_mode,
            "think_level": think_level,
            "context_topic": context_topic,
            "no_context": bool(no_context),
            "task_title": task_title,
            "task_description": task_description,
            "task_priority": task_priority or "medium",
            "project_id": project_id,
            "workflow_id": workflow_id,
            "workflow_inputs": workflow_inputs or {},
            "metadata": metadata or {},
            "invoke_token_sha256": invoke_digest,
            "created_at": _utc_iso(now),
            "updated_at": _utc_iso(now),
            "last_run_at": None,
            "next_run_at": _utc_iso(_next_schedule_time(schedule, after=now))
            if normalized_status == "active"
            else None,
            "last_session_id": None,
            "last_task_id": None,
        }
        rows = self._load_rows()
        rows.append(row)
        self._write_rows(rows)
        return self._to_record(row), invoke_plain

    def rotate_invoke_token(
        self, automation_id: str
    ) -> tuple[BackgroundSessionAutomationRecord, str]:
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
        raise ValueError(f"Background session automation not found: {automation_id}")

    def clear_invoke_token(self, automation_id: str) -> BackgroundSessionAutomationRecord:
        rows = self._load_rows()
        now = _utc_now()
        for row in rows:
            if str(row.get("automation_id") or "") != automation_id:
                continue
            row["invoke_token_sha256"] = None
            row["updated_at"] = _utc_iso(now)
            self._write_rows(rows)
            return self._to_record(row)
        raise ValueError(f"Background session automation not found: {automation_id}")

    def set_status(self, automation_id: str, status: str) -> BackgroundSessionAutomationRecord:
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
        raise ValueError(f"Background session automation not found: {automation_id}")

    def delete(self, automation_id: str) -> dict[str, Any]:
        rows = self._load_rows()
        kept = [row for row in rows if str(row.get("automation_id") or "") != automation_id]
        if len(kept) == len(rows):
            raise ValueError(f"Background session automation not found: {automation_id}")
        self._write_rows(kept)
        return {"ok": True, "automation_id": automation_id, "deleted": True}

    def due(
        self,
        *,
        as_of: str | None = None,
        limit: int = 50,
    ) -> list[BackgroundSessionAutomationRecord]:
        cutoff = _parse_ts(as_of) or _utc_now()
        rows: list[BackgroundSessionAutomationRecord] = []
        for row in self.list(status="active", limit=max(1, int(limit)) * 4):
            next_run_at = _parse_ts(row.next_run_at)
            if next_run_at is None:
                continue
            if next_run_at <= cutoff:
                rows.append(row)
            if len(rows) >= max(1, int(limit)):
                break
        return rows

    def mark_run(
        self,
        automation_id: str,
        *,
        run_at: str,
        last_session_id: str | None,
        last_task_id: str | None,
    ) -> BackgroundSessionAutomationRecord:
        rows = self._load_rows()
        run_ts = _parse_ts(run_at) or _utc_now()
        for row in rows:
            if str(row.get("automation_id") or "") != automation_id:
                continue
            row["last_run_at"] = _utc_iso(run_ts)
            row["last_session_id"] = last_session_id
            row["last_task_id"] = last_task_id
            row["updated_at"] = _utc_iso(run_ts)
            row["next_run_at"] = _utc_iso(
                _next_schedule_time(str(row.get("schedule") or ""), after=run_ts)
            )
            self._write_rows(rows)
            return self._to_record(row)
        raise ValueError(f"Background session automation not found: {automation_id}")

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
        self.path.write_text(
            json.dumps({"automations": rows}, indent=2, ensure_ascii=True, sort_keys=True) + "\n",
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
    def _to_record(row: dict[str, Any]) -> BackgroundSessionAutomationRecord:
        normalized_engine, normalized_runner = _normalize_engine(
            str(row.get("engine") or "native"),
            str(row.get("runner_kind") or "chat"),
        )
        workflow_inputs = row.get("workflow_inputs")
        metadata = row.get("metadata")
        return BackgroundSessionAutomationRecord(
            automation_id=str(row.get("automation_id") or ""),
            name=str(row.get("name") or ""),
            prompt=str(row.get("prompt") or ""),
            schedule=str(row.get("schedule") or ""),
            status=str(row.get("status") or "active"),
            engine=normalized_engine,
            runner_kind=normalized_runner,
            scout_kind=_normalize_scout_kind(str(row.get("scout_kind") or "scout")),
            cwd=str(row.get("cwd")) if row.get("cwd") else None,
            provider=str(row.get("provider")) if row.get("provider") else None,
            model=str(row.get("model")) if row.get("model") else None,
            web_mode=str(row.get("web_mode") or "auto"),
            top_k=max(1, int(row.get("top_k") or 8)),
            agent_profile=str(row.get("agent_profile")) if row.get("agent_profile") else None,
            permission_mode=str(row.get("permission_mode")) if row.get("permission_mode") else None,
            approval_mode=str(row.get("approval_mode")) if row.get("approval_mode") else None,
            think_level=str(row.get("think_level")) if row.get("think_level") else None,
            context_topic=str(row.get("context_topic")) if row.get("context_topic") else None,
            no_context=bool(row.get("no_context")),
            task_title=str(row.get("task_title")) if row.get("task_title") else None,
            task_description=str(row.get("task_description"))
            if row.get("task_description")
            else None,
            task_priority=str(row.get("task_priority") or "medium"),
            project_id=str(row.get("project_id")) if row.get("project_id") else None,
            workflow_id=str(row.get("workflow_id")) if row.get("workflow_id") else None,
            workflow_inputs=workflow_inputs if isinstance(workflow_inputs, dict) else {},
            metadata=metadata if isinstance(metadata, dict) else {},
            invoke_token_sha256=str(row.get("invoke_token_sha256"))
            if row.get("invoke_token_sha256")
            else None,
            created_at=str(row.get("created_at")) if row.get("created_at") else None,
            updated_at=str(row.get("updated_at")) if row.get("updated_at") else None,
            last_run_at=str(row.get("last_run_at")) if row.get("last_run_at") else None,
            next_run_at=str(row.get("next_run_at")) if row.get("next_run_at") else None,
            last_session_id=str(row.get("last_session_id")) if row.get("last_session_id") else None,
            last_task_id=str(row.get("last_task_id")) if row.get("last_task_id") else None,
        )


class BackgroundSessionAutomationRunner:
    """Preview and execute recurring scout/background-session automations."""

    def __init__(self, *, services: ServeServices):
        self.services = services
        self.store = BackgroundSessionAutomationStore(services.settings.paths.state_dir)

    def preview_run(
        self,
        automation_id: str,
        *,
        as_of: str | None = None,
        message: str | None = None,
    ) -> dict[str, Any]:
        record = self._require_record(automation_id)
        run_at = _parse_ts(as_of) or _utc_now()
        workforce_preview = self._workforce_preview(record)
        if workforce_preview is not None:
            return {
                "automation_id": record.automation_id,
                "name": record.name,
                "run_at": _utc_iso(run_at),
                "workforce_preview": workforce_preview,
                "next_run_at": _utc_iso(_next_schedule_time(record.schedule, after=run_at)),
            }
        workflow_preview = self._workflow_preview(record)
        task_preview = self._task_preview(record, run_at)
        request = self._build_request(
            record=record,
            run_at=run_at,
            workflow_preview=workflow_preview,
            task_context=task_preview,
            extra_message=message,
        )
        return {
            "automation_id": record.automation_id,
            "name": record.name,
            "run_at": _utc_iso(run_at),
            "session_request": request.model_dump(mode="json"),
            "task_preview": task_preview,
            "workflow_preview": workflow_preview,
            "next_run_at": _utc_iso(_next_schedule_time(record.schedule, after=run_at)),
        }

    def run(
        self,
        automation_id: str,
        *,
        as_of: str | None = None,
        detach: bool = True,
        message: str | None = None,
    ) -> dict[str, Any]:
        record = self._require_record(automation_id)
        run_at = _parse_ts(as_of) or _utc_now()
        workforce_row = self._workforce_row(record)
        if workforce_row is not None:
            from brain.workforce import WorkforceRunner

            workforce_run = WorkforceRunner(services=self.services).run(
                spec=workforce_row.spec,
                dry_run=False,
                detach=detach,
            )
            first_session_id = self._first_workforce_session_id(workforce_run)
            updated = self.store.mark_run(
                automation_id,
                run_at=_utc_iso(run_at),
                last_session_id=first_session_id,
                last_task_id=None,
            )
            return {
                "ok": workforce_run.get("status") != "failed",
                "automation": updated.to_dict(),
                "workforce_run": workforce_run,
                "session": {
                    "session_id": first_session_id or "",
                    "status": workforce_run.get("status") or "",
                },
                "task": None,
                "workflow": None,
            }
        workflow_preview = self._workflow_preview(record)
        task_payload, task_id = self._create_task_context(record, run_at)
        request = self._build_request(
            record=record,
            run_at=run_at,
            workflow_preview=workflow_preview,
            task_context=task_payload,
            extra_message=message,
        )
        if detach and self.services.session_supervisor is not None:
            session = self.services.session_supervisor.start_session(request)
        else:
            session = start_background_session(
                services=self.services,
                request=request,
                schedule=detach,
            )
            if not detach:
                session = run_background_session_once(session.session_id, services=self.services)
        updated = self.store.mark_run(
            automation_id,
            run_at=_utc_iso(run_at),
            last_session_id=session.session_id,
            last_task_id=task_id,
        )
        return {
            "ok": True,
            "automation": updated.to_dict(),
            "session": session.model_dump(mode="json"),
            "task": task_payload,
            "workflow": workflow_preview,
        }

    def run_due(
        self,
        *,
        as_of: str | None = None,
        limit: int = 20,
        detach: bool = True,
    ) -> dict[str, Any]:
        runs = [
            self.run(row.automation_id, as_of=as_of, detach=detach)
            for row in self.store.due(as_of=as_of, limit=limit)
        ]
        return {"count": len(runs), "due_only": True, "runs": runs}

    def _require_record(self, automation_id: str) -> BackgroundSessionAutomationRecord:
        record = self.store.get(automation_id)
        if record is None:
            raise ValueError(f"Background session automation not found: {automation_id}")
        return record

    def _workforce_row(self, record: BackgroundSessionAutomationRecord):
        metadata = record.metadata or {}
        workforce_id = str(metadata.get("workforce_id") or "").strip()
        if metadata.get("managed_by") != "workforce" or not workforce_id:
            return None
        from brain.workforce import WorkforceRegistry

        row = WorkforceRegistry(settings=self.services.settings).get_workforce(workforce_id)
        if row is None:
            raise ValueError(f"Unknown or disabled workforce: {workforce_id}")
        return row

    def _workforce_preview(
        self, record: BackgroundSessionAutomationRecord
    ) -> dict[str, Any] | None:
        row = self._workforce_row(record)
        if row is None:
            return None
        return {
            "workforce_id": row.spec.id,
            "title": row.spec.title,
            "version": row.spec.version,
            "schedule": row.spec.schedule,
            "roles": [role.id for role in row.spec.roles],
            "source_path": row.source_path,
        }

    @staticmethod
    def _first_workforce_session_id(workforce_run: dict[str, Any]) -> str | None:
        for role_run in workforce_run.get("role_runs") or []:
            session_id = str(role_run.get("session_id") or "").strip()
            if session_id:
                return session_id
        return None

    def _workflow_preview(self, record: BackgroundSessionAutomationRecord) -> dict[str, Any] | None:
        if not record.workflow_id:
            return None
        row = WorkflowRegistry(settings=self.services.settings).get_workflow(record.workflow_id)
        if row is None:
            raise ValueError(f"Unknown or disabled workflow: {record.workflow_id}")
        return {
            "workflow_id": row.spec.id,
            "title": row.spec.title,
            "description": row.spec.description,
            "version": row.spec.version,
            "inputs": record.workflow_inputs or {},
            "source_path": row.source_path,
        }

    def _task_preview(
        self,
        record: BackgroundSessionAutomationRecord,
        run_at: datetime,
    ) -> dict[str, Any] | None:
        if not (record.task_title or record.task_description or record.project_id):
            return None
        return {
            "title": record.task_title or record.name,
            "description": record.task_description or record.prompt,
            "priority": record.task_priority,
            "project_id": record.project_id,
            "due_date": _utc_iso(run_at),
        }

    def _create_task_context(
        self,
        record: BackgroundSessionAutomationRecord,
        run_at: datetime,
    ) -> tuple[dict[str, Any] | None, str | None]:
        preview = self._task_preview(record, run_at)
        if preview is None:
            return None, None
        task = ProjectStore(self.services.settings.paths.db_path).create_task(
            title=str(preview["title"]),
            description=str(preview["description"]),
            priority=str(preview["priority"]),
            due_date=str(preview["due_date"]),
            project_id=str(preview["project_id"])
            if preview.get("project_id") is not None
            else None,
            owner="background_session_automation",
        )
        return task.model_dump(mode="json"), task.task_id

    def _build_request(
        self,
        *,
        record: BackgroundSessionAutomationRecord,
        run_at: datetime,
        workflow_preview: dict[str, Any] | None,
        task_context: dict[str, Any] | None,
        extra_message: str | None = None,
    ) -> BackgroundSessionStartRequest:
        goal_parts = [record.prompt.strip()]
        if extra_message and extra_message.strip():
            goal_parts.append(
                "\n".join(
                    [
                        "Trigger context:",
                        extra_message.strip(),
                    ]
                )
            )
        if task_context:
            goal_parts.append(
                "\n".join(
                    [
                        "Scheduled task context:",
                        f"- task_id: {task_context.get('task_id', 'pending')}",
                        f"- title: {task_context.get('title', '')}",
                        f"- description: {task_context.get('description', '')}",
                        f"- priority: {task_context.get('priority', '')}",
                    ]
                )
            )
        if workflow_preview:
            goal_parts.append(
                "\n".join(
                    [
                        "Workflow context:",
                        f"- workflow_id: {workflow_preview.get('workflow_id', '')}",
                        f"- title: {workflow_preview.get('title', '')}",
                        f"- description: {workflow_preview.get('description', '') or ''}",
                        f"- inputs_json: {json.dumps(workflow_preview.get('inputs') or {}, sort_keys=True, ensure_ascii=True)}",  # noqa: E501
                    ]
                )
            )
        goal_parts.append(
            (
                "Run a governed sleep-time pass. Convert raw history into reusable future "
                "context, propose durable memory updates for review, and avoid external side effects."  # noqa: E501
                if _normalize_scout_kind(record.scout_kind) == "sleep_time"
                else "Operate as a recurring scout agent. Capture findings, risks, and concrete next actions."  # noqa: E501
            )
        )
        metadata = {
            **(record.metadata or {}),
            "automation_id": record.automation_id,
            "automation_name": record.name,
            "scout_kind": _normalize_scout_kind(record.scout_kind),
            "sleep_time": _normalize_scout_kind(record.scout_kind) == "sleep_time",
            "scheduled_run_at": _utc_iso(run_at),
            "workflow_id": record.workflow_id,
            "workflow_inputs": record.workflow_inputs or {},
            "task_title": record.task_title,
            "task_project_id": record.project_id,
            **({"task_id": task_context.get("task_id")} if task_context else {}),
        }
        return BackgroundSessionStartRequest(
            engine=record.engine,  # type: ignore[arg-type]
            runner_kind=record.runner_kind,  # type: ignore[arg-type]
            goal="\n\n".join(part for part in goal_parts if part.strip()),
            title=f"{record.name} @ {_utc_iso(run_at)}",
            cwd=record.cwd,
            provider=record.provider or ("openai" if record.engine == "native" else record.engine),
            model=record.model,
            web_mode=record.web_mode,
            top_k=record.top_k,
            agent_profile=record.agent_profile,
            permission_mode=record.permission_mode,
            approval_mode=record.approval_mode,
            think_level=record.think_level,
            detach=True,
            metadata={
                **metadata,
                "context_topic": record.context_topic or record.prompt,
                "no_context": record.no_context,
            },
        )


__all__ = [
    "BackgroundSessionAutomationRecord",
    "BackgroundSessionAutomationRunner",
    "BackgroundSessionAutomationStore",
]
