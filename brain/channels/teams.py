"""Microsoft Teams channel adapter for the gateway runtime."""

import asyncio
from collections import deque
from dataclasses import dataclass, field
import time
from typing import Any, Awaitable, Callable

from brain.connectors.teams_bot import (
    TeamsConversationReferenceStore,
    bot_app_credentials,
    normalize_activity,
    request_bot_connector_token,
    send_bot_connector_activity,
    split_reply_activities,
)
from brain.config import get_settings
from brain.gateway.envelope import MessageEnvelope
from brain.gateway.gateway import GatewayReply
from brain.gateway.inbound_dedupe import IdempotencyConflictError


@dataclass
class TeamsChannelAdapter:
    """Expose a Teams Bot Framework message endpoint as a gateway channel.

    This adapter intentionally reuses the existing gateway flow:
    Teams Activity -> MessageEnvelope -> GatewayRuntime.handle_message().
    """

    host: str
    port: int
    state_dir: Any
    path: str = "/api/messages"
    auth_mode: str = "token"
    auth_token: str | None = None
    rate_limit_per_minute: int = 0
    trusted_proxies: tuple[str, ...] = ()
    trusted_proxy_user_header: str = "x-forwarded-user"
    trusted_proxy_required_headers: tuple[str, ...] = ()
    trusted_proxy_allow_users: tuple[str, ...] = ()
    _on_message: Callable[[MessageEnvelope], Awaitable[GatewayReply]] | None = field(
        default=None,
        init=False,
        repr=False,
    )
    name: str = "teams"

    def __post_init__(self) -> None:
        self.path = "/" + str(self.path or "/api/messages").strip("/")
        self.app = self._build_app()

    async def start(
        self,
        on_message: Callable[[MessageEnvelope], Awaitable[GatewayReply]],
    ) -> None:  # pragma: no cover - network-bound adapter path
        self._on_message = on_message
        try:
            import uvicorn
        except Exception as exc:
            raise RuntimeError("uvicorn is required for Teams channel adapter.") from exc
        config = uvicorn.Config(self.app, host=self.host, port=self.port, log_level="info")
        server = uvicorn.Server(config)
        await server.serve()

    async def send(
        self,
        peer_id: str,
        text: str,
        thread_id: str | None = None,
        **kwargs: Any,
    ) -> None:
        _ = kwargs
        reference = TeamsConversationReferenceStore(self.state_dir).resolve(peer_id)
        if reference is None:
            raise RuntimeError(f"No Teams conversation reference found for peer_id={peer_id!r}.")
        app_id, password = bot_app_credentials(get_settings())
        token = await asyncio.to_thread(
            request_bot_connector_token,
            app_id=app_id,
            password=password,
        )
        activities = split_reply_activities(
            text,
            reply_to_id=str(thread_id or ""),
        )
        for activity in activities:
            await asyncio.to_thread(
                send_bot_connector_activity,
                reference,
                activity,
                token=token,
            )

    def _build_app(self):
        try:
            from fastapi import FastAPI, HTTPException, Request
        except Exception as exc:  # pragma: no cover - dependency path
            raise RuntimeError("fastapi is required for Teams channel adapter.") from exc

        app = FastAPI(title="SecondBrain Teams Gateway", version="0.1.0")
        rate_limit_lock = asyncio.Lock()
        rate_limit_events: dict[str, deque[float]] = {}

        async def _enforce_rate_limit(request: Request, *, peer_hint: str = "") -> None:
            limit = max(0, int(self.rate_limit_per_minute or 0))
            if limit <= 0:
                return
            identity = (
                peer_hint
                or (str(request.client.host or "").strip() if request.client else "")
                or "unknown"
            )
            now = time.monotonic()
            cutoff = now - 60.0
            async with rate_limit_lock:
                bucket = rate_limit_events.setdefault(identity, deque())
                while bucket and bucket[0] <= cutoff:
                    bucket.popleft()
                if len(bucket) >= limit:
                    raise HTTPException(
                        status_code=429, detail="Teams adapter rate limit exceeded."
                    )
                bucket.append(now)

        async def _authorize_request(request: Request) -> str | None:
            mode = str(self.auth_mode or "token").strip().lower()
            if mode == "none":
                return None
            if mode == "token":
                expected = str(self.auth_token or "").strip()
                if not expected:
                    raise HTTPException(status_code=503, detail="Teams channel token is missing.")
                header = str(request.headers.get("authorization") or "").strip()
                token = header[7:].strip() if header.lower().startswith("bearer ") else ""
                if not token:
                    token = str(request.headers.get("x-teams-channel-token") or "").strip()
                if token != expected:
                    raise HTTPException(status_code=401, detail="Unauthorized.")
                return None
            if mode == "trusted_proxy":
                trusted = {item.strip() for item in self.trusted_proxies if item and item.strip()}
                client_host = str(request.client.host or "").strip() if request.client else ""
                if not trusted:
                    raise HTTPException(status_code=503, detail="Trusted proxy list is empty.")
                if client_host not in trusted:
                    raise HTTPException(status_code=401, detail="Untrusted proxy source.")
                for header_name in self.trusted_proxy_required_headers:
                    if not request.headers.get(header_name):
                        raise HTTPException(
                            status_code=401,
                            detail=f"Missing required proxy header: {header_name}",
                        )
                user_header = str(self.trusted_proxy_user_header or "x-forwarded-user").lower()
                proxy_user = str(request.headers.get(user_header) or "").strip()
                allowed = {
                    item.strip() for item in self.trusted_proxy_allow_users if item and item.strip()
                }
                if allowed and proxy_user not in allowed:
                    raise HTTPException(status_code=403, detail="Proxy user is not allowed.")
                return proxy_user or None
            raise HTTPException(status_code=503, detail=f"Unsupported Teams auth mode: {mode}")

        @app.get("/health")
        async def health() -> dict[str, Any]:
            return {"status": "ok", "channel": "teams", "path": self.path}

        @app.post(self.path)
        async def messages(request: Request) -> dict[str, Any]:
            proxy_user = await _authorize_request(request)
            activity = await request.json()
            turn = normalize_activity(activity, headers=dict(request.headers))
            await _enforce_rate_limit(request, peer_hint=turn.user_id or turn.conversation_id)
            TeamsConversationReferenceStore(self.state_dir).upsert(turn.conversation_reference)
            if not turn.is_message or not turn.text:
                return {
                    "accepted": True,
                    "ignored": True,
                    "reason": "non_message_or_empty_text",
                    "conversation_reference": turn.conversation_reference.to_dict(),
                }
            envelope = MessageEnvelope.create(
                channel="teams",
                peer_id=turn.user_id or turn.conversation_id or "teams_unknown",
                thread_id=turn.conversation_id or None,
                text=turn.text,
                attachments=turn.raw_activity.get("attachments") or None,
                metadata={
                    "activity_id": turn.activity_id,
                    "channel_id": turn.channel_id,
                    "conversation_id": turn.conversation_id,
                    "conversation_reference": turn.conversation_reference.to_dict(),
                    "idempotency_key": f"teams:{turn.channel_id}:{turn.activity_id}",
                    "proxy_user": proxy_user,
                    "service_url": turn.service_url,
                    "tenant_id": turn.tenant_id,
                    "user_name": turn.user_name,
                },
            )
            try:
                reply = await self._dispatch_message(envelope)
            except IdempotencyConflictError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            return {
                "accepted": True,
                "session_id": reply.session_id,
                "agent_id": reply.agent_id,
                "approval_request_id": reply.approval_request_id,
                "reply_activities": split_reply_activities(
                    reply.text,
                    reply_to_id=turn.activity_id,
                ),
                "conversation_reference": turn.conversation_reference.to_dict(),
            }

        return app

    async def _dispatch_message(self, envelope: MessageEnvelope) -> GatewayReply:
        if self._on_message is None:
            raise RuntimeError("No gateway message handler configured for Teams adapter.")
        return await self._on_message(envelope)
