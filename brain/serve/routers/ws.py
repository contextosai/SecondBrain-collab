"""WebSocket route for live push to serve-ui."""

from __future__ import annotations

import asyncio
import logging
import secrets
from typing import Iterable

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect, status

from brain.serve.auth import normalize_auth_token_value
from brain.serve.services import ServeServices
from brain.serve.ws_hub import EventType, HubEvent, WSHub, get_hub

logger = logging.getLogger(__name__)


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    @router.websocket("/ws")
    async def ws_endpoint(
        websocket: WebSocket,
        token: str | None = Query(
            None, description="Auth token (bearer). Required when server enforces auth."
        ),
        events: str | None = Query(
            None,
            description="Comma-separated event-type filter (default: all)",
        ),
    ) -> None:
        # Accept early so we can send a close frame with a reason on auth failure.
        if not await _authorize(websocket, token, auth_token):
            return
        await websocket.accept()

        hub: WSHub = get_hub()
        filter_set = _parse_event_filter(events)
        sub = hub.subscribe(event_types=filter_set)

        logger.info(
            "ws subscribe: sid=%s filter=%s subscribers=%d",
            sub.sid,
            sorted(filter_set) if filter_set else "*",
            hub.subscriber_count(),
        )

        reader_task = asyncio.create_task(_client_reader(websocket))
        try:
            while True:
                event: HubEvent | None = await sub.queue.get()
                if event is None:
                    # Sentinel: hub shutdown or explicit unsubscribe.
                    break
                try:
                    await websocket.send_text(event.to_json())
                except (WebSocketDisconnect, RuntimeError):
                    break
        finally:
            reader_task.cancel()
            try:
                await reader_task
            except (asyncio.CancelledError, Exception):
                pass
            hub.unsubscribe(sub.sid)
            try:
                await websocket.close()
            except RuntimeError:
                pass
            logger.info(
                "ws unsubscribe: sid=%s subscribers=%d",
                sub.sid,
                hub.subscriber_count(),
            )

    return router


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


async def _authorize(
    websocket: WebSocket,
    token: str | None,
    expected: str | None,
) -> bool:
    """Return True if the connection is allowed to proceed."""
    expected_token = normalize_auth_token_value(expected)
    if not expected_token:
        # Auth disabled on this server — accept anyone.
        return True
    if secrets.compare_digest(normalize_auth_token_value(token), expected_token):
        return True
    header = websocket.headers.get("authorization", "").strip()
    if header.lower().startswith("bearer "):
        if secrets.compare_digest(normalize_auth_token_value(header[7:]), expected_token):
            return True
    # reject without accepting — client sees a 1008 policy-violation close.
    await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
    return False


def _parse_event_filter(raw: str | None) -> set[str] | None:
    if not raw:
        return None
    parts: Iterable[str] = (p.strip() for p in raw.split(","))
    cleaned = {p for p in parts if p}
    return cleaned or None


async def _client_reader(websocket: WebSocket) -> None:
    """Drain any client-sent frames (used for client-side pings / close).

    Clients don't need to send anything for our push-only protocol, but
    keeping the read path alive ensures we notice disconnects promptly.
    """
    try:
        while True:
            msg = await websocket.receive_text()
            # No-op: the protocol is push-only. Clients implementing an
            # app-level ping can send `{"type":"ping"}` and we'll simply
            # ignore it here — the hub heartbeat serves the same purpose.
            if msg == "__close__":
                return
    except WebSocketDisconnect:
        return
    except Exception:  # noqa: BLE001
        logger.debug("ws reader ended with unexpected exception", exc_info=True)


__all__ = ["build_router", "EventType"]
