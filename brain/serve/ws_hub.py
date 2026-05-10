"""In-process WebSocket hub for live push to serve-ui.

Adapted from the managed-agents platform WS hub to SB's local-first shape:
* Single in-process broadcaster — no Redis relay, no cross-host fan-out.
* One global "room" (SB is single-user), but each subscriber supplies an
  optional ``event_types`` filter so the client only pays for the events
  it cares about.
* App-level ``hub.heartbeat`` message every ``heartbeat_seconds`` so
  browser clients can implement a "no message in N seconds → close and
  reconnect" watchdog (browsers cannot observe native WS ping frames).
* Thread-safe: emit() can be called from any thread (daemon supervisor,
  SQLite-backed stores, request handlers) — broadcasts run on the
  hub's own event loop via ``asyncio.run_coroutine_threadsafe``.

Public surface:
* :class:`HubEvent` — typed payload
* :class:`EventType` — short dotted string constants (not an Enum so
  third-party emitters can extend trivially)
* :class:`WSHub` — ``subscribe()``/``unsubscribe()``/``emit()``
* :func:`get_hub()` — process-wide singleton lazily started on first use
* :func:`emit(event_type, payload)` — convenience wrapper, never raises
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Iterable

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Event taxonomy — short dotted strings, extendable without code changes
# ---------------------------------------------------------------------------


class EventType:
    """Canonical event-type strings. Not exhaustive — new events don't need
    to be listed here for the hub to accept them; this is a documentation
    surface + a set of known values for filter validation."""

    HUB_HEARTBEAT = "hub.heartbeat"
    HUB_WELCOME = "hub.welcome"

    # daemon + worker
    DAEMON_TICK = "daemon.tick"
    DAEMON_STARTED = "daemon.started"
    DAEMON_STOPPED = "daemon.stopped"

    # background sessions
    SESSION_CREATED = "session.created"
    SESSION_STATUS = "session.status"
    SESSION_COMPLETED = "session.completed"
    SESSION_FAILED = "session.failed"
    SESSION_SWEPT = "session.swept"

    # decisions
    DECISION_EMITTED = "decision.emitted"

    # notifications
    NOTIFICATION_NEW = "notification.new"
    NOTIFICATION_READ = "notification.read"
    NOTIFICATION_ARCHIVED = "notification.archived"

    # task queue
    TASK_ENQUEUED = "task.enqueued"
    TASK_CLAIMED = "task.claimed"
    TASK_COMPLETED = "task.completed"
    TASK_FAILED = "task.failed"

    # approvals
    APPROVAL_CREATED = "approval.created"
    APPROVAL_RESOLVED = "approval.resolved"


@dataclass
class HubEvent:
    """A single broadcast event."""

    event_type: str
    payload: dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)
    event_id: str = field(default_factory=lambda: f"ev_{uuid.uuid4().hex[:12]}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "event_type": self.event_type,
            "timestamp": self.timestamp,
            "payload": self.payload,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)


# ---------------------------------------------------------------------------
# Subscriber
# ---------------------------------------------------------------------------


@dataclass
class _Subscriber:
    sid: str
    event_types: set[str] | None  # None = all events
    queue: asyncio.Queue  # bounded; overflow drops oldest
    connected_at: float = field(default_factory=time.time)

    def matches(self, event_type: str) -> bool:
        if self.event_types is None:
            return True
        return event_type in self.event_types


# ---------------------------------------------------------------------------
# Hub
# ---------------------------------------------------------------------------


class WSHub:
    """Thread-safe, asyncio-backed broadcaster.

    Typical flow:

    * The FastAPI app starts the hub inside its ``lifespan`` (calling
      :meth:`start` on the running event loop).
    * Synchronous emitters call :meth:`emit` from any thread; the hub
      schedules a broadcast on its loop via
      ``asyncio.run_coroutine_threadsafe``.
    * Each WebSocket connection calls :meth:`subscribe` and iterates over
      the returned queue, shipping events down the socket.

    The hub never raises into emitter call-sites — a hub that stops
    working must not break the primary subsystems that feed it.
    """

    DEFAULT_QUEUE_MAX = 512
    DEFAULT_HEARTBEAT_SECONDS = 30

    def __init__(
        self,
        *,
        queue_max: int = DEFAULT_QUEUE_MAX,
        heartbeat_seconds: int = DEFAULT_HEARTBEAT_SECONDS,
    ) -> None:
        self._queue_max = queue_max
        self._heartbeat_seconds = heartbeat_seconds
        self._subscribers: dict[str, _Subscriber] = {}
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._heartbeat_task: asyncio.Task | None = None
        self._started = False

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    def start(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """Bind the hub to an event loop. Called from the FastAPI lifespan."""
        if self._started:
            return
        self._loop = loop or asyncio.get_event_loop()
        self._started = True
        self._heartbeat_task = self._loop.create_task(self._heartbeat_loop())

    async def stop(self) -> None:
        """Cancel the heartbeat task and drop all subscribers."""
        if self._heartbeat_task is not None:
            self._heartbeat_task.cancel()
            try:
                await self._heartbeat_task
            except (asyncio.CancelledError, Exception):
                pass
        with self._lock:
            subs = list(self._subscribers.values())
            self._subscribers.clear()
        for sub in subs:
            try:
                sub.queue.put_nowait(None)
            except asyncio.QueueFull:
                pass
        self._started = False

    @property
    def started(self) -> bool:
        return self._started

    # ------------------------------------------------------------------
    # subscribe / unsubscribe
    # ------------------------------------------------------------------

    def subscribe(self, event_types: Iterable[str] | None = None) -> _Subscriber:
        """Register a subscriber. Returns the subscriber handle; caller
        iterates ``.queue`` to receive events."""
        sid = f"s_{uuid.uuid4().hex[:10]}"
        normalised = set(event_types) if event_types is not None else None
        sub = _Subscriber(
            sid=sid,
            event_types=normalised,
            queue=asyncio.Queue(maxsize=self._queue_max),
        )
        with self._lock:
            self._subscribers[sid] = sub
        # Welcome frame so client sees the subscription is live.
        self._enqueue(
            sub,
            HubEvent(
                event_type=EventType.HUB_WELCOME,
                payload={
                    "sid": sid,
                    "heartbeat_seconds": self._heartbeat_seconds,
                    "filter": sorted(normalised) if normalised else None,
                },
            ),
        )
        return sub

    def unsubscribe(self, sid: str) -> None:
        with self._lock:
            sub = self._subscribers.pop(sid, None)
        if sub is not None:
            try:
                sub.queue.put_nowait(None)
            except asyncio.QueueFull:
                pass

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    # ------------------------------------------------------------------
    # emit
    # ------------------------------------------------------------------

    def emit(self, event_type: str, payload: dict[str, Any] | None = None) -> None:
        """Broadcast a new event. Safe to call from any thread."""
        if not self._started or self._loop is None:
            # Hub not initialised — silently drop. Emitters should
            # continue to work even when the server isn't running.
            return
        event = HubEvent(event_type=event_type, payload=payload or {})
        try:
            fut = asyncio.run_coroutine_threadsafe(self._broadcast(event), self._loop)
            # Don't block — fire and forget. Exceptions are logged inside.
            fut.add_done_callback(self._drain_future)
        except RuntimeError:
            # Loop already closed — nothing to do.
            pass

    async def emit_async(self, event_type: str, payload: dict[str, Any] | None = None) -> None:
        """Async variant for callers that are already on the loop."""
        if not self._started:
            return
        await self._broadcast(HubEvent(event_type=event_type, payload=payload or {}))

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------

    async def _broadcast(self, event: HubEvent) -> None:
        with self._lock:
            subs = [sub for sub in self._subscribers.values() if sub.matches(event.event_type)]
        for sub in subs:
            self._enqueue(sub, event)

    def _enqueue(self, sub: _Subscriber, event: HubEvent) -> None:
        try:
            sub.queue.put_nowait(event)
        except asyncio.QueueFull:
            # Drop the oldest so slow clients don't corrupt the system.
            try:
                sub.queue.get_nowait()
                sub.queue.put_nowait(event)
            except asyncio.QueueEmpty:
                pass

    async def _heartbeat_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(self._heartbeat_seconds)
                await self._broadcast(
                    HubEvent(
                        event_type=EventType.HUB_HEARTBEAT,
                        payload={"subscribers": self.subscriber_count()},
                    )
                )
        except asyncio.CancelledError:
            raise

    @staticmethod
    def _drain_future(fut) -> None:  # noqa: ANN001
        try:
            fut.result()
        except Exception:  # noqa: BLE001
            logger.debug("hub broadcast coroutine errored", exc_info=True)


# ---------------------------------------------------------------------------
# Process-wide singleton
# ---------------------------------------------------------------------------


_HUB_LOCK = threading.Lock()
_HUB: WSHub | None = None


def get_hub() -> WSHub:
    """Return the process-wide hub, creating it lazily.

    The instance is not started; call :meth:`WSHub.start` from the
    FastAPI lifespan (or any asyncio context) before the first emit.
    Callers that emit from sync paths before a server runs will simply
    no-op — see :meth:`WSHub.emit`.
    """
    global _HUB
    with _HUB_LOCK:
        if _HUB is None:
            _HUB = WSHub()
        return _HUB


def emit(event_type: str, payload: dict[str, Any] | None = None) -> None:
    """Convenience emit that looks up the singleton. Never raises."""
    try:
        get_hub().emit(event_type, payload or {})
    except Exception:  # noqa: BLE001
        logger.debug("hub.emit failed for %s", event_type, exc_info=True)
