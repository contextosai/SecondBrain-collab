"""Conversation improvement routes."""

from __future__ import annotations

import asyncio
from typing import Any, AsyncIterator

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from brain.chat.session_store import SessionStore
from brain.improvement.service import ImprovementService

from ..auth import require_auth
from ..chat_runtime import sse_event
from ..models import ImprovementSessionRunRequest
from ..services import ServeServices


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    def _require_session(session_id: str) -> None:
        session_store = SessionStore(services.event_log)
        if not session_store.exists(session_id):
            raise HTTPException(status_code=404, detail="Session not found.")

    @router.post("/improvement/conversations/session/run")
    async def improvement_session_run(
        request: Request,
        payload: ImprovementSessionRunRequest,
    ) -> Any:
        require_auth(request, auth_token)
        _require_session(payload.session_id)

        def run_once(on_event=None):
            return ImprovementService().run_session(
                payload.session_id,
                provider=payload.provider,
                attempts=payload.attempts,
                metric_threshold=payload.metric_threshold,
                judge_threshold=payload.judge_threshold,
                synthetic_guards=payload.synthetic_guards,
                synthetic_pack=payload.synthetic_pack,
                on_event=on_event,
            )

        if not payload.stream:
            try:
                report = await asyncio.to_thread(run_once)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            return report.model_dump(mode="json")

        async def stream() -> AsyncIterator[bytes]:
            queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
            loop = asyncio.get_running_loop()

            def emit(event_type: str, event_payload: dict[str, Any]) -> None:
                loop.call_soon_threadsafe(
                    queue.put_nowait,
                    {"type": event_type, "payload": event_payload},
                )

            async def run_job() -> None:
                try:
                    await asyncio.to_thread(run_once, emit)
                except KeyError as exc:
                    emit(
                        "improvement_error",
                        {"session_id": payload.session_id, "message": str(exc)},
                    )
                except Exception as exc:  # pragma: no cover - defensive stream fallback
                    emit(
                        "improvement_error",
                        {"session_id": payload.session_id, "message": str(exc)},
                    )
                finally:
                    loop.call_soon_threadsafe(queue.put_nowait, None)

            task = asyncio.create_task(run_job())
            try:
                while True:
                    item = await queue.get()
                    if item is None:
                        break
                    yield sse_event(item)
            finally:
                await task

        return StreamingResponse(stream(), media_type="text/event-stream")

    @router.get("/improvement/conversations/reports/{batch_id}")
    def improvement_report(request: Request, batch_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            report = ImprovementService().report(batch_id=batch_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return report.model_dump(mode="json")

    return router
