"""Async OAuth elicitation flow for connectors that need user consent.

Replaces blocking ``input()``-based device-code prompts. The connector's
auth driver creates a flow (``manager.start(...)``) and returns the
``request_id`` plus user-facing URL/code to whatever surface the user is
on (CLI, MCP elicitation, web UI, …). When the user completes the
browser handshake, a callback (or a polling MCP tool) posts the token
via :meth:`OAuthFlowManager.deliver_token`; the awaiting connector wakes
up and proceeds.

This mirrors the structure of :class:`brain.kernel.approvals.ApprovalRegistry`
deliberately — single-event-loop, one :class:`asyncio.Event` per request,
``snapshot``-friendly state, idempotent terminal transitions.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any
from uuid import uuid4

logger = logging.getLogger(__name__)

__all__ = [
    "OAuthFlowManager",
    "OAuthFlowRequest",
    "OAuthFlowState",
    "get_default_oauth_flow_manager",
    "reset_default_oauth_flow_manager",
]


class OAuthFlowState(str, Enum):
    """Lifecycle of an outstanding OAuth flow."""

    PENDING = "pending"  # request created, waiting for user
    AUTHORIZED = "authorized"
    EXPIRED = "expired"
    DENIED = "denied"

    @property
    def is_terminal(self) -> bool:
        return self in {
            OAuthFlowState.AUTHORIZED,
            OAuthFlowState.EXPIRED,
            OAuthFlowState.DENIED,
        }


@dataclass
class OAuthFlowRequest:
    """A single pending OAuth flow.

    Mutated in place by :class:`OAuthFlowManager`; never share across
    event loops without a lock.
    """

    request_id: str
    provider: str
    scopes: list[str]
    authorize_url: str
    user_code: str | None = None
    verification_uri: str | None = None
    # Monotonic deadline (matches the rest of the codebase's clock choice).
    expires_at: float = 0.0
    state: OAuthFlowState = OAuthFlowState.PENDING
    token: dict[str, Any] | None = None
    denial_reason: str | None = None
    # Lazily created so the manager can rebuild Events on snapshot/load.
    _event: asyncio.Event = field(default_factory=asyncio.Event, repr=False, compare=False)

    def to_public_dict(self) -> dict[str, Any]:
        """Caller-safe view (no :class:`asyncio.Event`, no raw token)."""

        return {
            "request_id": self.request_id,
            "provider": self.provider,
            "scopes": list(self.scopes),
            "authorize_url": self.authorize_url,
            "user_code": self.user_code,
            "verification_uri": self.verification_uri,
            "expires_at": self.expires_at,
            "state": self.state.value,
        }


# ---------------------------------------------------------------------------
# Manager
# ---------------------------------------------------------------------------


class OAuthFlowManager:
    """Process-singleton registry of pending OAuth flows.

    Usage::

        manager = get_default_oauth_flow_manager()
        request = manager.start("m365", ["Mail.Read"], authorize_url=url, ...)
        token = await manager.wait_for_token(request.request_id, timeout=300)
        if token is None:
            raise RuntimeError("user did not authorize")

    Idempotent in the terminal direction: posting a token to an
    already-authorized flow is a no-op; denying an authorized flow is a
    no-op; etc. ``KeyError`` is raised only for *unknown* request_ids —
    expired or denied flows still resolve cleanly.
    """

    def __init__(self) -> None:
        self._flows: dict[str, OAuthFlowRequest] = {}

    # ------------------------------------------------------------------
    # Mutators
    # ------------------------------------------------------------------

    def start(
        self,
        provider: str,
        scopes: list[str],
        *,
        authorize_url: str,
        user_code: str | None = None,
        verification_uri: str | None = None,
        ttl_s: float = 600.0,
        request_id: str | None = None,
    ) -> OAuthFlowRequest:
        if not str(provider).strip():
            raise ValueError("provider must be non-empty")
        if not str(authorize_url).strip():
            raise ValueError("authorize_url must be non-empty")
        if ttl_s <= 0:
            raise ValueError("ttl_s must be > 0")
        rid = request_id or uuid4().hex
        if rid in self._flows:
            raise ValueError(f"oauth flow request_id {rid!r} already exists")
        flow = OAuthFlowRequest(
            request_id=rid,
            provider=str(provider).strip(),
            scopes=[str(s).strip() for s in scopes if str(s).strip()],
            authorize_url=str(authorize_url).strip(),
            user_code=user_code,
            verification_uri=verification_uri,
            expires_at=time.monotonic() + float(ttl_s),
        )
        self._flows[rid] = flow
        return flow

    def deliver_token(self, request_id: str, token: dict[str, Any]) -> None:
        """Mark *request_id* AUTHORIZED with *token*. Wakes any waiters.

        Idempotent: a second call on the same request is a no-op (the
        first decision wins).
        """

        flow = self._flows.get(request_id)
        if flow is None:
            raise KeyError(f"no oauth flow for request_id {request_id!r}")
        if flow.state.is_terminal:
            logger.debug(
                "oauth_flow: ignoring deliver_token for %s (state=%s)",
                request_id,
                flow.state.value,
            )
            return
        flow.token = dict(token)
        flow.state = OAuthFlowState.AUTHORIZED
        flow._event.set()

    def deny(self, request_id: str, reason: str = "") -> None:
        """Mark *request_id* DENIED. Wakes any waiters; idempotent."""

        flow = self._flows.get(request_id)
        if flow is None:
            raise KeyError(f"no oauth flow for request_id {request_id!r}")
        if flow.state.is_terminal:
            return
        flow.state = OAuthFlowState.DENIED
        flow.denial_reason = str(reason or "")
        flow._event.set()

    # ------------------------------------------------------------------
    # Awaiters
    # ------------------------------------------------------------------

    async def wait_for_token(
        self,
        request_id: str,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any] | None:
        """Block until *request_id* terminates.

        * Returns the token dict on AUTHORIZED.
        * Returns ``None`` on EXPIRED, DENIED, or *timeout*.
        * Raises :class:`KeyError` only for an unknown ``request_id``.

        Multiple concurrent waiters on the same request all get the same
        answer; the underlying :class:`asyncio.Event` stays set after
        terminating, so late awaiters return immediately.
        """

        flow = self._flows.get(request_id)
        if flow is None:
            raise KeyError(f"no oauth flow for request_id {request_id!r}")

        # If the flow already expired by wall-clock but nobody noticed,
        # transition it here so the waiter sees the right state.
        self._mark_if_expired(flow)
        if flow.state.is_terminal:
            return flow.token if flow.state is OAuthFlowState.AUTHORIZED else None

        # Cap the wait at the request's own deadline so a forgotten flow
        # can never hang forever even with timeout=None.
        remaining = max(0.0, flow.expires_at - time.monotonic())
        effective_timeout = remaining if timeout is None else min(float(timeout), remaining)

        try:
            await asyncio.wait_for(flow._event.wait(), timeout=effective_timeout)
        except asyncio.TimeoutError:
            # The wait elapsed — if that was because the request expired,
            # reflect it in the state; otherwise leave the flow PENDING so
            # a later waiter can try again with a longer timeout.
            self._mark_if_expired(flow)
            return flow.token if flow.state is OAuthFlowState.AUTHORIZED else None

        return flow.token if flow.state is OAuthFlowState.AUTHORIZED else None

    # ------------------------------------------------------------------
    # Inspection / housekeeping
    # ------------------------------------------------------------------

    def get(self, request_id: str) -> OAuthFlowRequest | None:
        flow = self._flows.get(request_id)
        if flow is None:
            return None
        self._mark_if_expired(flow)
        return flow

    def pending(self) -> list[OAuthFlowRequest]:
        out: list[OAuthFlowRequest] = []
        for flow in self._flows.values():
            self._mark_if_expired(flow)
            if flow.state is OAuthFlowState.PENDING:
                out.append(flow)
        return out

    def cleanup_expired(self) -> int:
        """Drop terminal-state flows whose deadline has passed.

        Returns the number of entries removed. Keeps *recent* terminal
        flows around briefly so a late waiter still gets an answer — but
        purges anything past its own ``expires_at``.
        """

        removed = 0
        now = time.monotonic()
        # Mark first so PENDING-but-past-deadline flips to EXPIRED.
        for flow in list(self._flows.values()):
            self._mark_if_expired(flow, now=now)
        for rid, flow in list(self._flows.items()):
            if flow.state.is_terminal and flow.expires_at < now:
                self._flows.pop(rid, None)
                removed += 1
        return removed

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _mark_if_expired(self, flow: OAuthFlowRequest, *, now: float | None = None) -> None:
        if flow.state is not OAuthFlowState.PENDING:
            return
        now_v = time.monotonic() if now is None else now
        if flow.expires_at <= now_v:
            flow.state = OAuthFlowState.EXPIRED
            flow._event.set()


# ---------------------------------------------------------------------------
# Default singleton
# ---------------------------------------------------------------------------


_DEFAULT_MANAGER: OAuthFlowManager | None = None


def get_default_oauth_flow_manager() -> OAuthFlowManager:
    """Lazy process-wide manager. Cheap; safe to call repeatedly."""

    global _DEFAULT_MANAGER
    if _DEFAULT_MANAGER is None:
        _DEFAULT_MANAGER = OAuthFlowManager()
    return _DEFAULT_MANAGER


def reset_default_oauth_flow_manager() -> None:
    """Drop the singleton (tests only)."""

    global _DEFAULT_MANAGER
    _DEFAULT_MANAGER = None
