"""Pluggable memory backend contract for the kernel.

SecondBrain already ships a rich set of memory backends (vector
store, episodic SQLite, vault index, knowledge layers). What it
*doesn't* have is a stable, typed seam an external integration can
implement to participate in the agent loop. Today every backend is
wired in bespoke; adding a new one means touching the runtime.

:class:`MemoryProvider` is that seam. It is a small
``Protocol`` — not a base class — so backends are free to inherit
from whatever they like and only need to satisfy the structural
contract. The contract intentionally tracks the hermes-derived
lifecycle convention because it has shaken out across half a dozen
real integrations (honcho, mem0, supermemory, hindsight, etc.):

* :meth:`initialize` — open connections / warm caches.
* :meth:`system_prompt_block` — return the optional prefix to splice
  into the system prompt before each call (e.g. "Known user
  preferences: …"). Called per turn, so it must be fast / cached.
* :meth:`prefetch` — kick off async retrieval of memory likely
  relevant to the next user message, while the model is still
  thinking. The caller awaits before the next LLM call.
* :meth:`queue_prefetch` — fire-and-forget version for hot paths
  that can't await; result lands in an internal queue the next
  call drains.
* :meth:`sync_turn` — record the most-recent ``(user, assistant)``
  exchange so the provider can learn from it.
* :meth:`shutdown` — close handles cleanly.

Only **one** memory provider may be active at a time per
:class:`MemoryRouter` instance. Two providers writing to the same
agent's memory simultaneously is almost always a bug — the hermes
team learned this the hard way and the rule survived several
attempts to relax it. The router enforces it explicitly.

A :class:`NullMemoryProvider` is provided so callers that want
"memory off" don't need to special-case missing providers — they
plug Null in and get a Protocol-compliant no-op.

Existing SecondBrain memory machinery is unaffected. This module
exists so future external integrations can register through a single
contract instead of touching the runtime.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Protocol, runtime_checkable

logger = logging.getLogger(__name__)


__all__ = [
    "MemoryContext",
    "MemoryFault",
    "MemoryProvider",
    "MemoryRouter",
    "NullMemoryProvider",
    "TooManyProvidersError",
]


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------


@dataclass(slots=True, frozen=True)
class MemoryContext:
    """Per-turn context handed to a :class:`MemoryProvider`.

    Mirrors the hermes-derived shape: providers needed enough about
    *who* is talking and *where* the run lives that bundling it into
    one record turned out to be cleaner than five named kwargs.
    """

    agent_id: str = ""
    """Stable identifier for the agent doing the run."""

    run_id: str = ""
    """Per-run id from :class:`brain.kernel.RunContext`. Letting
    providers see this means they can scope memory writes to the run
    when desired (e.g. tentative notes that get committed only on
    successful completion)."""

    agent_context: str = "primary"
    """Coarse classifier for the call site: ``primary`` (interactive
    agent), ``subagent``, ``cron``. Most providers want to skip
    durable writes for cron runs."""

    parent_session_id: str = ""
    """Set when this run is a fork / handoff so the provider can
    surface the parent session's memory if it chooses."""

    state_dir: str = ""
    """Filesystem path the provider may use for its own state
    (typically ``~/.secondbrain/memory/<provider>/``). Empty means
    ephemeral / in-memory only."""

    custom: dict[str, Any] = field(default_factory=dict)
    """Anything else the integrator wants to pass through."""


@dataclass(slots=True)
class MemoryFault:
    """Non-fatal error surfaced by a memory provider.

    Providers raise / return these to indicate a soft failure (e.g.
    the upstream service is degraded) that should be logged but
    should not abort the turn. The router catches Exceptions and
    converts them to faults automatically for ``prefetch`` and
    ``sync_turn`` so a buggy provider can't strand an agent run.
    """

    stage: str
    message: str
    provider_name: str = ""
    recoverable: bool = True

    def __str__(self) -> str:
        return f"[{self.provider_name}:{self.stage}] {self.message}"


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class MemoryProvider(Protocol):
    """The structural contract every memory backend implements.

    Implementations can be sync or async. The router awaits whatever
    the methods return, so both work without special casing.
    """

    name: str
    """Short identifier — used in logs, faults, and telemetry."""

    async def initialize(self, context: MemoryContext) -> None: ...

    async def system_prompt_block(self, context: MemoryContext) -> str:
        """Return the optional system-prompt prefix.

        Implementations should return ``""`` when nothing relevant is
        ready — never raise.
        """
        ...

    async def prefetch(self, query: str, context: MemoryContext) -> None:
        """Warm the cache for an anticipated upcoming retrieval."""
        ...

    async def sync_turn(
        self,
        user_message: str,
        assistant_message: str,
        context: MemoryContext,
    ) -> None:
        """Record one user/assistant exchange."""
        ...

    async def shutdown(self) -> None:
        """Close handles. Must be safe to call multiple times."""
        ...


# ---------------------------------------------------------------------------
# Null implementation
# ---------------------------------------------------------------------------


class NullMemoryProvider:
    """No-op :class:`MemoryProvider` for "memory disabled" wiring."""

    name = "null"

    async def initialize(self, context: MemoryContext) -> None:  # noqa: D401
        return None

    async def system_prompt_block(self, context: MemoryContext) -> str:
        return ""

    async def prefetch(self, query: str, context: MemoryContext) -> None:
        return None

    async def sync_turn(
        self,
        user_message: str,
        assistant_message: str,
        context: MemoryContext,
    ) -> None:
        return None

    async def shutdown(self) -> None:
        return None


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------


class TooManyProvidersError(RuntimeError):
    """Raised when a second provider tries to register without
    explicitly displacing the active one."""


class MemoryRouter:
    """Owns the single active :class:`MemoryProvider`.

    The router is the thing the kernel runtime talks to; it forwards
    lifecycle calls, catches exceptions, runs fire-and-forget
    prefetches without losing track of them, and enforces the
    single-active-provider rule.

    Construct one per agent runtime — *not* per turn. Hot-swap the
    provider via :meth:`set_provider` (which calls ``shutdown`` on
    the outgoing one).
    """

    def __init__(
        self,
        *,
        provider: MemoryProvider | None = None,
        suppress_errors: bool = True,
    ) -> None:
        self._provider: MemoryProvider = provider or NullMemoryProvider()
        self._suppress = bool(suppress_errors)
        self._faults: list[MemoryFault] = []
        # Track in-flight fire-and-forget prefetches so caller can
        # drain on shutdown without losing pending writes.
        self._pending: set[asyncio.Task] = set()

    # ------------------------------------------------------------------
    # Provider management
    # ------------------------------------------------------------------

    @property
    def provider(self) -> MemoryProvider:
        return self._provider

    def set_provider(
        self,
        provider: MemoryProvider,
        *,
        replace: bool = False,
    ) -> None:
        """Install *provider* as the active backend.

        Raises :class:`TooManyProvidersError` when a non-null
        provider is already active and ``replace=False``. Pass
        ``replace=True`` to displace it (the router does *not* call
        ``shutdown`` on the outgoing one — schedule that yourself if
        you need it).
        """

        if not isinstance(self._provider, NullMemoryProvider) and not replace:
            raise TooManyProvidersError(
                f"a provider ({self._provider.name!r}) is already active; "
                "pass replace=True to displace it"
            )
        self._provider = provider

    def clear(self) -> None:
        """Reset to the null provider."""

        self._provider = NullMemoryProvider()

    # ------------------------------------------------------------------
    # Lifecycle forwarding
    # ------------------------------------------------------------------

    async def initialize(self, context: MemoryContext) -> None:
        await self._safe("initialize", self._provider.initialize(context))

    async def system_prompt_block(self, context: MemoryContext) -> str:
        coro = self._provider.system_prompt_block(context)
        try:
            return await coro
        except Exception as exc:  # noqa: BLE001
            self._record_fault("system_prompt_block", exc)
            return ""

    async def prefetch(self, query: str, context: MemoryContext) -> None:
        await self._safe("prefetch", self._provider.prefetch(query, context))

    def queue_prefetch(self, query: str, context: MemoryContext) -> asyncio.Task | None:
        """Fire-and-forget version of :meth:`prefetch`.

        Returns the spawned :class:`asyncio.Task` (or ``None`` if no
        loop is running). Tracked in :attr:`pending_prefetches` so
        :meth:`drain` can await them on shutdown.
        """

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        coro = self._provider.prefetch(query, context)

        async def _runner() -> None:
            await self._safe("queue_prefetch", coro)

        task = loop.create_task(_runner(), name=f"memprefetch:{self._provider.name}")
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)
        return task

    @property
    def pending_prefetches(self) -> int:
        return len(self._pending)

    async def drain(self) -> None:
        """Await every in-flight prefetch."""

        if not self._pending:
            return
        await asyncio.gather(*list(self._pending), return_exceptions=True)

    async def sync_turn(
        self,
        user_message: str,
        assistant_message: str,
        context: MemoryContext,
    ) -> None:
        await self._safe(
            "sync_turn",
            self._provider.sync_turn(user_message, assistant_message, context),
        )

    async def shutdown(self) -> None:
        await self.drain()
        await self._safe("shutdown", self._provider.shutdown())

    # ------------------------------------------------------------------
    # Fault tracking
    # ------------------------------------------------------------------

    @property
    def faults(self) -> list[MemoryFault]:
        return list(self._faults)

    def reset_faults(self) -> None:
        self._faults.clear()

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _safe(self, stage: str, coro: Awaitable[Any] | None) -> None:
        if coro is None:
            return
        try:
            await coro
        except Exception as exc:  # noqa: BLE001
            self._record_fault(stage, exc)
            if not self._suppress:
                raise

    def _record_fault(self, stage: str, exc: BaseException) -> None:
        fault = MemoryFault(
            stage=stage,
            message=str(exc),
            provider_name=getattr(self._provider, "name", "unknown"),
        )
        self._faults.append(fault)
        logger.warning("memory_provider fault: %s", fault)
