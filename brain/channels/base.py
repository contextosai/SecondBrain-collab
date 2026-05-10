"""Channel adapter interface for gateway runtime."""

from __future__ import annotations

from typing import Awaitable, Callable, Protocol

from brain.gateway.envelope import MessageEnvelope
from brain.gateway.gateway import GatewayReply


class ChannelAdapter(Protocol):
    name: str

    async def start(
        self,
        on_message: Callable[[MessageEnvelope], Awaitable[GatewayReply]],
    ) -> None: ...

    async def send(
        self,
        peer_id: str,
        text: str,
        thread_id: str | None = None,
        **kwargs,
    ) -> None: ...
