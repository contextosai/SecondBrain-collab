"""FastAPI HTTP channel adapter for gateway runtime."""

import asyncio
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from pydantic import BaseModel, Field

from brain.gateway.envelope import MessageEnvelope
from brain.gateway.gateway import GatewayReply


class ChatRequest(BaseModel):
    person_id: str | None = None
    channel_peer_id: str | None = None
    message: str
    idempotency_key: str | None = None
    agent: str | None = None
    thread_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ChatResponse(BaseModel):
    reply: str
    session_id: str
    agent_id: str
    approval_request_id: str | None = None
    degraded: bool = False
    degradation_reason: str | None = None
    provider_failures: list[dict[str, str]] = Field(default_factory=list)


class ApprovalRequest(BaseModel):
    person_id: str | None = None
    channel_peer_id: str | None = None


@dataclass
class HTTPChannelAdapter:
    host: str
    port: int
    runtime: Any | None = None
    rate_limit_per_minute: int = 0
    auth_mode: str = "none"
    auth_token: str | None = None
    trusted_proxies: tuple[str, ...] = ()
    trusted_proxy_user_header: str = "x-forwarded-user"
    trusted_proxy_required_headers: tuple[str, ...] = ()
    trusted_proxy_allow_users: tuple[str, ...] = ()

    name: str = "http"

    def __post_init__(self) -> None:
        self._on_message: Callable[[MessageEnvelope], Awaitable[GatewayReply]] | None = None
        self.app = self._build_app()

    async def start(
        self,
        on_message: Callable[[MessageEnvelope], Awaitable[GatewayReply]],
    ) -> None:
        self._on_message = on_message
        try:
            import uvicorn
        except Exception as exc:  # pragma: no cover - runtime dependency path
            raise RuntimeError("uvicorn is required for HTTP gateway runtime.") from exc

        config = uvicorn.Config(self.app, host=self.host, port=self.port, log_level="info")
        server = uvicorn.Server(config)
        await server.serve()

    async def send(
        self,
        peer_id: str,
        text: str,
        thread_id: str | None = None,
        **kwargs,
    ) -> None:
        _ = (peer_id, text, thread_id, kwargs)
        return None

    def _build_app(self):
        try:
            from fastapi import FastAPI, HTTPException, Request
        except Exception as exc:  # pragma: no cover - runtime dependency path
            raise RuntimeError("fastapi is required for HTTP channel adapter.") from exc

        app = FastAPI(title="SecondBrain Gateway", version="0.1.0")
        rate_limit_lock = asyncio.Lock()
        rate_limit_events: dict[str, deque[float]] = {}

        async def _enforce_rate_limit(
            request: Request,
            *,
            route: str,
            peer_hint: str | None = None,
            proxy_user: str | None = None,
        ) -> None:
            limit = max(0, int(self.rate_limit_per_minute or 0))
            if limit <= 0:
                return
            identity = (
                str(proxy_user or "").strip()
                or str(peer_hint or "").strip()
                or (str(request.client.host or "").strip() if request.client else "")
                or "unknown"
            )
            key = f"{route}:{identity}"
            now = time.monotonic()
            cutoff = now - 60.0
            async with rate_limit_lock:
                bucket = rate_limit_events.get(key)
                if bucket is None:
                    bucket = deque()
                    rate_limit_events[key] = bucket
                while bucket and bucket[0] <= cutoff:
                    bucket.popleft()
                if len(bucket) >= limit:
                    raise HTTPException(
                        status_code=429,
                        detail=f"Rate limit exceeded for {route}. Limit={limit}/min.",
                    )
                bucket.append(now)

        async def _authorize_request(request: Request) -> str | None:
            mode = str(self.auth_mode or "none").strip().lower()
            if mode == "none":
                return None

            if mode == "token":
                expected = str(self.auth_token or "").strip()
                if not expected:
                    raise HTTPException(
                        status_code=503, detail="HTTP token auth is enabled but token is missing."
                    )
                header = str(request.headers.get("authorization") or "").strip()
                token = ""
                if header.lower().startswith("bearer "):
                    token = header[7:].strip()
                if not token:
                    token = str(request.headers.get("x-gateway-token") or "").strip()
                if token != expected:
                    raise HTTPException(status_code=401, detail="Unauthorized.")
                return None

            if mode == "trusted_proxy":
                trusted = {item.strip() for item in self.trusted_proxies if item and item.strip()}
                client_host = str(request.client.host or "").strip() if request.client else ""
                if not trusted:
                    raise HTTPException(
                        status_code=503,
                        detail="Trusted-proxy auth is enabled but trusted_proxies is empty.",
                    )
                if client_host not in trusted:
                    raise HTTPException(status_code=401, detail="Untrusted proxy source.")

                for header_name in self.trusted_proxy_required_headers:
                    if not request.headers.get(header_name):
                        raise HTTPException(
                            status_code=401, detail=f"Missing required proxy header: {header_name}"
                        )

                user_header = (
                    str(self.trusted_proxy_user_header or "x-forwarded-user").strip().lower()
                )
                user = str(request.headers.get(user_header) or "").strip()
                if not user:
                    raise HTTPException(
                        status_code=401, detail="Missing trusted proxy user header."
                    )
                allowed_users = {
                    item.strip() for item in self.trusted_proxy_allow_users if item and item.strip()
                }
                if allowed_users and user not in allowed_users:
                    raise HTTPException(
                        status_code=403, detail="Proxy-authenticated user is not allowed."
                    )
                return user

            raise HTTPException(status_code=503, detail=f"Unsupported HTTP auth mode: {mode}")

        @app.get("/health")
        async def health(request: Request, verbose: bool = False) -> dict[str, Any]:
            if not verbose or self.runtime is None or not hasattr(self.runtime, "health_snapshot"):
                return {"status": "ok"}
            proxy_user = await _authorize_request(request)
            await _enforce_rate_limit(request, route="health_verbose", proxy_user=proxy_user)
            return await self.runtime.health_snapshot()

        @app.get("/metrics")
        async def metrics(request: Request) -> Any:
            if self.runtime is None or not hasattr(self.runtime, "metrics_snapshot"):
                raise HTTPException(status_code=503, detail="Metrics are unavailable.")
            proxy_user = await _authorize_request(request)
            await _enforce_rate_limit(request, route="metrics", proxy_user=proxy_user)
            snapshot = await self.runtime.metrics_snapshot()
            payload = self.runtime.format_prometheus_metrics(snapshot)
            try:
                from fastapi.responses import PlainTextResponse
            except Exception as exc:  # pragma: no cover - defensive
                raise RuntimeError("fastapi plain text response support is required.") from exc
            return PlainTextResponse(content=payload, media_type="text/plain; version=0.0.4")

        @app.post("/chat", response_model=ChatResponse)
        async def chat(req: ChatRequest, request: Request) -> ChatResponse:
            from brain.gateway.inbound_dedupe import IdempotencyConflictError

            proxy_user = await _authorize_request(request)
            peer_id = req.channel_peer_id or req.person_id or "http_anon"
            idempotency_key = str(
                req.idempotency_key or request.headers.get("x-idempotency-key") or ""
            ).strip()
            await _enforce_rate_limit(
                request, route="chat", peer_hint=peer_id, proxy_user=proxy_user
            )
            envelope = MessageEnvelope.create(
                channel="http",
                peer_id=peer_id,
                thread_id=req.thread_id,
                text=req.message,
                metadata={
                    **req.metadata,
                    "person_id": req.person_id,
                    "agent": req.agent,
                    "proxy_user": proxy_user,
                    "idempotency_key": idempotency_key if idempotency_key else None,
                },
            )
            try:
                reply = await self._dispatch_message(envelope)
            except IdempotencyConflictError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            return ChatResponse(
                reply=reply.text,
                session_id=reply.session_id,
                agent_id=reply.agent_id,
                approval_request_id=reply.approval_request_id,
                degraded=bool(reply.degraded),
                degradation_reason=reply.degradation_reason,
                provider_failures=list(reply.provider_failures or []),
            )

        @app.post("/approve/{request_id}")
        async def approve(
            request_id: str, request: Request, req: ApprovalRequest | None = None
        ) -> dict[str, Any]:
            proxy_user = await _authorize_request(request)
            if self.runtime is None:
                raise HTTPException(status_code=503, detail="Adapter runtime is not configured.")
            req = req or ApprovalRequest()
            peer_id = req.channel_peer_id or req.person_id or proxy_user or "http_control"
            await _enforce_rate_limit(
                request, route="approve", peer_hint=peer_id, proxy_user=proxy_user
            )
            reply = await self.runtime.resolve_approval_request(
                request_id=request_id,
                approve=True,
                channel="http",
                peer_id=peer_id,
            )
            if reply.approval_request_id is None:
                detail = reply.text
                status_code = 404
                lowered = detail.lower()
                if "different identity" in lowered:
                    status_code = 403
                elif "already" in lowered:
                    status_code = 409
                raise HTTPException(status_code=status_code, detail=detail)
            return {"ok": True, "message": reply.text, "request_id": request_id}

        @app.post("/deny/{request_id}")
        async def deny(
            request_id: str, request: Request, req: ApprovalRequest | None = None
        ) -> dict[str, Any]:
            proxy_user = await _authorize_request(request)
            if self.runtime is None:
                raise HTTPException(status_code=503, detail="Adapter runtime is not configured.")
            req = req or ApprovalRequest()
            peer_id = req.channel_peer_id or req.person_id or proxy_user or "http_control"
            await _enforce_rate_limit(
                request, route="deny", peer_hint=peer_id, proxy_user=proxy_user
            )
            reply = await self.runtime.resolve_approval_request(
                request_id=request_id,
                approve=False,
                channel="http",
                peer_id=peer_id,
            )
            if reply.approval_request_id is None:
                detail = reply.text
                status_code = 404
                lowered = detail.lower()
                if "different identity" in lowered:
                    status_code = 403
                elif "already" in lowered:
                    status_code = 409
                raise HTTPException(status_code=status_code, detail=detail)
            return {"ok": True, "message": reply.text, "request_id": request_id}

        return app

    async def _dispatch_message(self, envelope: MessageEnvelope) -> GatewayReply:
        if self._on_message is not None:
            return await self._on_message(envelope)
        if self.runtime is None:
            raise RuntimeError("No message handler configured for HTTP adapter.")
        return await self.runtime.handle_message(envelope)
