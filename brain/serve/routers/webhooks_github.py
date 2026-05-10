"""GitHub webhook triggers for session and workflow automations."""

from __future__ import annotations

import json
import os
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from brain.automation_tokens import verify_github_webhook_signature
from brain.background_sessions.automations import (
    BackgroundSessionAutomationRunner,
    BackgroundSessionAutomationStore,
)
from brain.projects.store import ProjectStore
from brain.workflows.automations import WorkflowAutomationStore

from ..services import ServeServices


def _github_secret() -> str:
    return str(os.environ.get("SB_GITHUB_WEBHOOK_SECRET", "")).strip()


def _pr_message(payload: dict[str, Any]) -> str:
    pr = payload.get("pull_request") if isinstance(payload.get("pull_request"), dict) else {}
    repo = payload.get("repository") if isinstance(payload.get("repository"), dict) else {}
    full_name = str(repo.get("full_name") or "")
    action = str(payload.get("action") or "")
    num = pr.get("number")
    title = str(pr.get("title") or "")
    html_url = str(pr.get("html_url") or "")
    user = pr.get("user") if isinstance(pr.get("user"), dict) else {}
    login = str(user.get("login") or "")
    head = pr.get("head") if isinstance(pr.get("head"), dict) else {}
    branch = str(head.get("ref") or "")
    lines = [
        f"GitHub pull_request event action={action}",
        f"repo={full_name}",
        f"pr=#{num}",
        f"title={title}",
        f"author={login}",
        f"branch={branch}",
        f"url={html_url}",
    ]
    return "\n".join(lines)


def build_router(services: ServeServices) -> APIRouter:
    router = APIRouter()

    def _session_runner() -> BackgroundSessionAutomationRunner:
        return BackgroundSessionAutomationRunner(services=services)

    @router.post("/webhooks/github/session-automations/{automation_id}")
    async def github_trigger_session_automation(
        request: Request, automation_id: str
    ) -> dict[str, Any]:
        secret = _github_secret()
        if not secret:
            raise HTTPException(
                status_code=503,
                detail="GitHub webhooks require SB_GITHUB_WEBHOOK_SECRET in the serve environment.",
            )
        body = await request.body()
        sig = str(request.headers.get("x-hub-signature-256") or "")
        if not verify_github_webhook_signature(body=body, signature_header=sig, secret=secret):
            raise HTTPException(status_code=401, detail="Invalid GitHub webhook signature.")
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise HTTPException(status_code=400, detail="Invalid JSON body.") from None
        event = str(request.headers.get("x-github-event") or "")
        if event == "ping":
            return {"ok": True, "ignored": "ping"}
        store = BackgroundSessionAutomationStore(services.settings.paths.state_dir)
        record = store.get(automation_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Background session automation not found.")
        if record.status != "active":
            raise HTTPException(status_code=409, detail="Automation is not active.")
        if event != "pull_request":
            return {"ok": True, "ignored": f"event:{event}"}
        message = _pr_message(payload if isinstance(payload, dict) else {})
        runner = _session_runner()
        try:
            result = runner.run(automation_id, detach=True, message=message)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        services.event_log.log_event(
            event_type="github_webhook_session_automation",
            actor="system",
            session_id="serve:github_webhook",
            inputs={"automation_id": automation_id, "github_event": event},
            outputs={"last_session_id": (result.get("session") or {}).get("session_id")},
            status="completed",
            metadata={"component": "webhooks_github"},
        )
        return {"ok": True, **result}

    @router.post("/webhooks/github/workflow-automations/{automation_id}")
    async def github_trigger_workflow_automation(
        request: Request, automation_id: str
    ) -> dict[str, Any]:
        secret = _github_secret()
        if not secret:
            raise HTTPException(
                status_code=503,
                detail="GitHub webhooks require SB_GITHUB_WEBHOOK_SECRET in the serve environment.",
            )
        body = await request.body()
        sig = str(request.headers.get("x-hub-signature-256") or "")
        if not verify_github_webhook_signature(body=body, signature_header=sig, secret=secret):
            raise HTTPException(status_code=401, detail="Invalid GitHub webhook signature.")
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise HTTPException(status_code=400, detail="Invalid JSON body.") from None
        event = str(request.headers.get("x-github-event") or "")
        if event == "ping":
            return {"ok": True, "ignored": "ping"}
        store = WorkflowAutomationStore(services.settings.paths.state_dir)
        record = store.get(automation_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Workflow automation not found.")
        if record.status != "active":
            raise HTTPException(status_code=409, detail="Automation is not active.")
        if event != "pull_request":
            return {"ok": True, "ignored": f"event:{event}"}
        message = _pr_message(payload if isinstance(payload, dict) else {})
        try:
            result = store.run(
                automation_id,
                project_store=ProjectStore(services.settings.paths.db_path),
                message=message,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        services.event_log.log_event(
            event_type="github_webhook_workflow_automation",
            actor="system",
            session_id="serve:github_webhook",
            inputs={"automation_id": automation_id, "github_event": event},
            outputs={"task_id": (result.get("task") or {}).get("task_id")},
            status="completed",
            metadata={"component": "webhooks_github"},
        )
        return {"ok": True, **result}

    return router
