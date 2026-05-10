"""Chat session and chat execution routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from brain.background_sessions.store import BackgroundSessionStore
from brain.chat.session_store import SessionStore

from ..auth import request_actor_id, require_auth
from ..chat_runtime import cancel_chat_turn, resume_chat_approval, send_chat
from ..models import ChatApprovalResumeRequest, ChatSendRequest, ChatSessionBranchRequest
from ..payloads import session_detail_payload
from ..services import ServeServices, utc_now


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    @router.get("/chat/sessions")
    def chat_sessions(request: Request, limit: int = 100) -> dict[str, Any]:
        require_auth(request, auth_token)
        session_store = SessionStore(services.event_log)
        background_store = BackgroundSessionStore(services.settings.paths.db_path)
        background_by_id = {
            row.session_id: row.model_dump(mode="json")
            for row in background_store.list(limit=max(1, min(500, int(limit))) * 2)
        }
        rows = session_store.list_session_overviews(
            limit=max(1, min(500, int(limit))),
            max_chars=200,
        )
        payload_rows: list[dict[str, Any]] = []
        for row in rows:
            payload = row.to_dict()
            if payload["session_id"] in background_by_id:
                payload["background_session"] = background_by_id[payload["session_id"]]
            payload_rows.append(payload)
        return {"sessions": payload_rows}

    @router.get("/chat/sessions/{session_id}")
    def chat_session_detail(request: Request, session_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        session_store = SessionStore(services.event_log)
        if not session_store.exists(session_id):
            raise HTTPException(status_code=404, detail="Session not found.")
        return session_detail_payload(services, session_id)

    @router.get("/chat/sessions/{session_id}/messages")
    def chat_session_messages(
        request: Request,
        session_id: str,
        limit: int = 500,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        session_store = SessionStore(services.event_log)
        if not session_store.exists(session_id):
            raise HTTPException(status_code=404, detail="Session not found.")

        rows = services.event_log.get_chat_messages(session_id)
        clipped = rows[-max(1, min(2000, int(limit))) :]
        messages: list[dict[str, Any]] = []
        for row in clipped:
            messages.append(
                {
                    "id": str(row.get("id", "")),
                    "session_id": str(row.get("session_id", session_id)),
                    "role": str(row.get("role", "assistant")),
                    "content": str(row.get("content", "")),
                    "created_at": str(row.get("created_at", utc_now())),
                    "tokens_estimate": row.get("tokens_estimate"),
                }
            )
        return {"session_id": session_id, "messages": messages}

    @router.get("/chat/sessions/{session_id}/events")
    def chat_session_events(
        request: Request,
        session_id: str,
        after_event_id: int = 0,
        limit: int = 500,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        session_store = SessionStore(services.event_log)
        if not session_store.exists(session_id):
            raise HTTPException(status_code=404, detail="Session not found.")
        events = session_store.list_events(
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

    @router.post("/chat/sessions/{session_id}/branch")
    def branch_session(
        request: Request,
        session_id: str,
        body: ChatSessionBranchRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        session_store = SessionStore(services.event_log)
        if not session_store.exists(session_id):
            raise HTTPException(status_code=404, detail="Session not found.")
        branch = session_store.branch_from_resume_point(
            session_id,
            event_id=body.from_event_id,
            resume_cursor=body.resume_cursor,
            target_session_id=body.target_session_id,
            title=body.title,
        )
        return {
            "branched": True,
            "branch": branch,
            "detail": session_detail_payload(services, str(branch["session_id"])),
        }

    @router.delete("/chat/sessions/{session_id}")
    def delete_session(request: Request, session_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        session_store = SessionStore(services.event_log)
        if not session_store.exists(session_id):
            raise HTTPException(status_code=404, detail="Session not found.")
        session_store.delete(session_id)
        return {"ok": True, "session_id": session_id}

    @router.post("/chat/sessions/{session_id}/cancel")
    def cancel_session_turn(request: Request, session_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        session_store = SessionStore(services.event_log)
        if not session_store.exists(session_id):
            raise HTTPException(status_code=404, detail="Session not found.")
        return cancel_chat_turn(services, session_id, reason="operator_stop")

    @router.post("/chat/send")
    async def chat_send(request: Request, payload: ChatSendRequest) -> Any:
        require_auth(request, auth_token)
        return await send_chat(services, payload, actor_id=request_actor_id(request))

    @router.post("/chat/approvals/{request_id}/resume")
    async def resume_request(
        request: Request,
        request_id: str,
        body: ChatApprovalResumeRequest,
    ) -> Any:
        require_auth(request, auth_token)
        return await resume_chat_approval(services, request_id, body)

    return router
