"""Background session routes."""

from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from brain.background_sessions.models import BackgroundSessionStartRequest
from brain.background_sessions.runtime import (
    cancel_background_session,
    expire_background_session,
    pause_background_session,
    run_background_session_once,
    start_background_session,
)
from brain.background_sessions.session_channel import background_session_channel_projection
from brain.background_sessions.store import BackgroundSessionStore
from brain.chat.session_store import SessionStore
from brain.runtime.model_diagnostics import normalize_runtime_events, session_resume_hints

from ..auth import require_auth
from ..chat_runtime import sse_event
from ..models import (
    BackgroundSessionBranchRequest,
    BackgroundSessionRecoverRequest,
    BackgroundSessionResumeRequest,
    BackgroundSessionStartRequestModel,
)
from ..payloads import (
    agent_health_snapshot_payload,
    background_session_payload,
    session_detail_payload,
)
from ..services import ServeServices


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    def _store() -> BackgroundSessionStore:
        return BackgroundSessionStore(services.settings.paths.db_path)

    def _health_payload(
        store: BackgroundSessionStore,
        row: Any,
        *,
        include_chat: bool = False,
    ) -> dict[str, Any]:
        session_id = row.session_id
        checkpoints = [
            cp.model_dump(mode="json") for cp in store.list_checkpoints(session_id, limit=50)
        ]
        artifacts = [
            artifact.model_dump(mode="json")
            for artifact in store.list_artifacts(session_id, limit=100)
        ]
        payload: dict[str, Any] = {
            "session_id": session_id,
            "session": row.model_dump(mode="json"),
        }
        if SessionStore(services.event_log).exists(session_id):
            chat = session_detail_payload(services, session_id)
            if include_chat:
                payload["chat"] = chat
            payload["health"] = agent_health_snapshot_payload(
                services,
                row,
                events=chat.get("events", []),
                checkpoints=checkpoints,
                artifacts=artifacts,
                tool_calls=chat.get("tool_calls", []),
                inspection=chat.get("inspection"),
                resume_points=chat.get("resume_points", []),
                memory_review_proposals=chat.get("memory_review_proposals", []),
            )
        else:
            payload["health"] = agent_health_snapshot_payload(
                services,
                row,
                checkpoints=checkpoints,
                artifacts=artifacts,
            )
        return payload

    def _session_action_payload(
        record: Any,
        *,
        store: BackgroundSessionStore | None = None,
    ) -> dict[str, Any]:
        payload = background_session_payload(
            services,
            record,
            bg_store=store or _store(),
        )
        return {
            "session": payload,
            "health": payload.get("health"),
        }

    @router.get("/sessions")
    def list_sessions(
        request: Request,
        status: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = _store()
        rows = store.list(status=status, limit=max(1, min(500, int(limit))))
        return {
            "sessions": [background_session_payload(services, row, bg_store=store) for row in rows]
        }

    @router.post("/sessions/start")
    def start_session(
        request: Request,
        body: BackgroundSessionStartRequestModel,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        payload = BackgroundSessionStartRequest(
            session_id=body.session_id or f"bg_{uuid4().hex[:12]}",
            engine=body.engine,
            runner_kind=body.runner_kind,
            goal=body.goal,
            title=body.title,
            cwd=body.cwd,
            provider=body.provider,
            model=body.model,
            web_mode=body.web_mode,
            top_k=body.top_k,
            agent_profile=body.agent_profile,
            tool_sets=body.tool_sets,
            permission_mode=body.permission_mode,
            approval_mode=body.approval_mode,
            think_level=body.think_level,
            context_topic=body.context_topic,
            no_context=body.no_context,
            detach=body.detach,
            max_retries=body.max_retries,
            expires_at=body.expires_at,
            health_policy=(
                body.health_policy.model_dump(mode="json", exclude_none=True)
                if body.health_policy is not None
                else None
            ),
            metadata=body.metadata,
        )
        if body.detach and services.session_supervisor is not None:
            record = services.session_supervisor.start_session(payload)
        else:
            record = start_background_session(
                services=services, request=payload, schedule=body.detach
            )
            if not body.detach:
                from brain.background_sessions.runtime import run_background_session_once

                record = run_background_session_once(record.session_id, services=services)
        return _session_action_payload(record)

    @router.get("/sessions/{session_id}")
    def get_session(request: Request, session_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = _store()
        row = store.get(session_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Background session not found.")
        checkpoints = [
            cp.model_dump(mode="json") for cp in store.list_checkpoints(session_id, limit=50)
        ]
        artifacts = [
            artifact.model_dump(mode="json")
            for artifact in store.list_artifacts(session_id, limit=100)
        ]
        payload = {
            "session": row.model_dump(mode="json"),
            "checkpoints": checkpoints,
            "artifacts": artifacts,
        }
        health_payload = _health_payload(store, row, include_chat=True)
        payload["health"] = health_payload["health"]
        if "chat" in health_payload:
            payload["chat"] = health_payload["chat"]
            events = health_payload["chat"].get("events", [])
        else:
            events = []
        session_events = events if isinstance(events, list) else []
        payload["channel"] = background_session_channel_projection(row, session_events)
        payload["runtime_events"] = normalize_runtime_events(
            session_id=session_id,
            events=session_events,
            checkpoints=checkpoints,
        )
        payload["resume_hints"] = session_resume_hints(row.model_dump(mode="json"))
        return payload

    @router.get("/sessions/{session_id}/health/stream")
    async def stream_session_health(
        request: Request,
        session_id: str,
    ) -> StreamingResponse:
        require_auth(request, auth_token)
        store = _store()
        if store.get(session_id) is None:
            raise HTTPException(status_code=404, detail="Background session not found.")

        async def _stream() -> AsyncIterator[bytes]:
            last_digest = ""
            while True:
                row = store.get(session_id)
                if row is None:
                    break
                payload = _health_payload(store, row)
                digest = json.dumps(payload, sort_keys=True, ensure_ascii=True, default=str)
                if digest != last_digest:
                    last_digest = digest
                    yield sse_event({"type": "health_snapshot", "payload": payload})
                if row.status in {"completed", "failed", "cancelled"}:
                    break
                await asyncio.sleep(1.0)

        return StreamingResponse(_stream(), media_type="text/event-stream")

    @router.get("/sessions/{session_id}/events")
    def get_session_events(
        request: Request,
        session_id: str,
        after_event_id: int = 0,
        limit: int = 500,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        if _store().get(session_id) is None:
            raise HTTPException(status_code=404, detail="Background session not found.")
        events = SessionStore(services.event_log).list_events(
            session_id,
            after_event_id=max(0, int(after_event_id)),
            limit=max(1, min(2000, int(limit))),
        )
        return {
            "session_id": session_id,
            "events": [
                {
                    "event_id": event.event_id,
                    "session_id": event.session_id,
                    "ts": event.ts,
                    "type": event.type,
                    "payload": event.payload,
                }
                for event in events
            ],
        }

    @router.get("/sessions/{session_id}/events/stream")
    async def stream_session_events(
        request: Request,
        session_id: str,
        after_event_id: int = 0,
    ) -> StreamingResponse:
        require_auth(request, auth_token)
        store = _store()
        if store.get(session_id) is None:
            raise HTTPException(status_code=404, detail="Background session not found.")

        async def _stream() -> AsyncIterator[bytes]:
            cursor = max(0, int(after_event_id))
            session_store = SessionStore(services.event_log)
            while True:
                events = session_store.list_events(session_id, after_event_id=cursor, limit=250)
                for event in events:
                    cursor = max(cursor, event.event_id)
                    yield sse_event(
                        {
                            "type": event.type,
                            "payload": {
                                "event_id": event.event_id,
                                "session_id": event.session_id,
                                "ts": event.ts,
                                **event.payload,
                            },
                        }
                    )
                row = store.get(session_id)
                if row is None or row.status in {"completed", "failed", "cancelled"}:
                    break
                await asyncio.sleep(0.5)

        return StreamingResponse(_stream(), media_type="text/event-stream")

    @router.post("/sessions/{session_id}/resume")
    def resume_session(
        request: Request,
        session_id: str,
        body: BackgroundSessionResumeRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        if body.from_event_id is not None or str(body.resume_cursor or "").strip():
            session_store = SessionStore(services.event_log)
            background = _store().get(session_id)
            if background is None:
                raise HTTPException(status_code=404, detail="Background session not found.")
            branch = session_store.branch_from_resume_point(
                session_id,
                event_id=body.from_event_id,
                resume_cursor=body.resume_cursor,
                target_session_id=body.target_session_id,
                title=background.title or background.goal[:80],
            )
            payload = BackgroundSessionStartRequest(
                session_id=str(branch["session_id"]),
                engine=background.engine,
                runner_kind=background.runner_kind,
                goal=background.goal,
                title=background.title,
                cwd=background.cwd,
                provider=background.provider,
                model=background.model or None,
                web_mode=background.web_mode,
                top_k=background.top_k,
                agent_profile=background.agent_profile or None,
                permission_mode=background.permission_mode or None,
                approval_mode=background.approval_mode or None,
                think_level=background.think_level or None,
                detach=body.detach,
                max_retries=background.max_retries,
                expires_at=background.expires_at,
                parent_session_id=session_id,
                branch_source_event_id=branch["source_event_id"],
                branch_resume_cursor=body.resume_cursor,
                metadata={
                    **background.metadata,
                    "resume_context": branch["continuity"],
                    "resume_source_session_id": session_id,
                    "resume_source_event_id": branch["source_event_id"],
                    "resume_cursor": body.resume_cursor,
                },
            )
            if body.detach and services.session_supervisor is not None:
                record = services.session_supervisor.start_session(payload)
            else:
                record = start_background_session(
                    services=services, request=payload, schedule=body.detach
                )
                if not body.detach:
                    record = run_background_session_once(record.session_id, services=services)
            response = _session_action_payload(record)
            response.update({"branched": True, "branch": branch})
            return response
        if services.session_supervisor is not None and body.detach:
            record = services.session_supervisor.resume_session(session_id)
        else:
            record = run_background_session_once(session_id, services=services)
        return _session_action_payload(record)

    @router.post("/sessions/{session_id}/branch")
    def branch_session_from_checkpoint(
        request: Request,
        session_id: str,
        body: BackgroundSessionBranchRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = _store()
        parent = store.get(session_id)
        if parent is None:
            raise HTTPException(status_code=404, detail="Background session not found.")
        checkpoint = next(
            (
                row
                for row in store.list_checkpoints(session_id, limit=500)
                if row.checkpoint_id == body.from_checkpoint
            ),
            None,
        )
        if checkpoint is None:
            raise HTTPException(status_code=404, detail="Checkpoint not found.")
        payload = BackgroundSessionStartRequest(
            engine=parent.engine,
            runner_kind=parent.runner_kind,
            goal=body.goal,
            title=body.goal[:80],
            cwd=parent.cwd,
            provider=parent.provider or "openai",
            model=parent.model or None,
            web_mode=parent.web_mode,
            top_k=parent.top_k,
            agent_profile=parent.agent_profile or None,
            permission_mode=parent.permission_mode or None,
            approval_mode=parent.approval_mode or None,
            think_level=parent.think_level or None,
            detach=body.detach,
            max_retries=parent.max_retries,
            expires_at=parent.expires_at,
            parent_session_id=parent.session_id,
            branch_source_event_id=checkpoint.checkpoint_id,
            branch_resume_cursor=checkpoint.resume_cursor,
            metadata={
                **parent.metadata,
                "branched_from_session_id": parent.session_id,
                "branched_from_checkpoint_id": checkpoint.checkpoint_id,
                "branched_from_checkpoint_sequence": checkpoint.sequence,
            },
        )
        if body.detach and services.session_supervisor is not None:
            record = services.session_supervisor.start_session(payload)
        else:
            record = start_background_session(
                services=services, request=payload, schedule=body.detach
            )
            if not body.detach:
                record = run_background_session_once(record.session_id, services=services)
        response = _session_action_payload(record, store=store)
        response.update(
            {
                "branched": True,
                "parent_session_id": parent.session_id,
                "checkpoint": checkpoint.model_dump(mode="json"),
            }
        )
        return response

    @router.post("/sessions/{session_id}/recover")
    def recover_session(
        request: Request,
        session_id: str,
        body: BackgroundSessionRecoverRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = _store()
        record = store.get(session_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Background session not found.")
        if body.action == "resume":
            if body.detach and services.session_supervisor is not None:
                record = services.session_supervisor.resume_session(session_id)
            else:
                record = run_background_session_once(session_id, services=services)
        elif body.action == "cancel":
            if services.session_supervisor is not None:
                record = services.session_supervisor.cancel_session(session_id)
            else:
                record = cancel_background_session(services=services, session_id=session_id)
        else:
            record = expire_background_session(
                services=services,
                session_id=session_id,
            )
        payload = _session_action_payload(record, store=store)
        payload.update(
            {
                "action": body.action,
                "resume_hints": session_resume_hints(record.model_dump(mode="json")),
            }
        )
        return payload

    @router.post("/sessions/{session_id}/pause")
    def pause_session(request: Request, session_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        if services.session_supervisor is not None:
            record = services.session_supervisor.pause_session(session_id)
        else:
            record = pause_background_session(services=services, session_id=session_id)
        return _session_action_payload(record)

    @router.post("/sessions/{session_id}/cancel")
    def cancel_session(request: Request, session_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        if services.session_supervisor is not None:
            record = services.session_supervisor.cancel_session(session_id)
        else:
            record = cancel_background_session(services=services, session_id=session_id)
        return _session_action_payload(record)

    return router
