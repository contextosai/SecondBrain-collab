"""Agent-run lifecycle events + a small subscriber bus.

This module sits one layer *above* :mod:`brain.chat.transport_events` (which
covers connection / message-streaming concerns). The events here describe
what an agent run is *doing* — planning, thinking, invoking tools, spawning
sub-agents, compacting context, blowing a budget. Any consumer (REPL, turn
journal, dashboard, audit log, OTEL exporter) can subscribe to the bus and
receive a typed stream without polling kernel state.

Design choices:

* Events are plain frozen dataclasses — pattern-matchable, JSON-friendly.
* The bus is process-local and synchronous: ``emit`` calls every subscriber
  in registration order. Subscribers should not block; offload to a queue or
  background thread if they need to. Subscriber exceptions are *swallowed*
  and reported via an ``error_handler`` so a buggy subscriber cannot break
  an agent run.
* The bus is thread-safe for ``subscribe`` / ``unsubscribe`` / ``emit``.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

__all__ = [
    # Events
    "AgentEvent",
    "RunStarted",
    "RunCompleted",
    "RunFailed",
    "ThinkingStarted",
    "ThinkingEnded",
    "ToolInvoked",
    "ToolReturned",
    "TaskSpawned",
    "TaskReturned",
    "CompactionTriggered",
    "BudgetExhausted",
    "PlanRevised",
    "AggregationCompleted",
    "AssumptionInvalidated",
    # Bus
    "EventBus",
    "Subscription",
]


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------


def _now_ms() -> int:
    return int(time.time() * 1000)


@dataclass(frozen=True)
class _BaseEvent:
    run_id: str
    timestamp_ms: int = field(default_factory=_now_ms)


@dataclass(frozen=True)
class RunStarted(_BaseEvent):
    """An agent run has begun.

    Field order is unusual because :class:`_BaseEvent` already provides
    defaults for ``run_id`` and ``timestamp_ms``; subclasses with required
    fields therefore have to supply defaults too. We use empty-string
    sentinels and validate in callers when needed.
    """

    agent_name: str = ""
    intent: str = ""


@dataclass(frozen=True)
class RunCompleted(_BaseEvent):
    agent_name: str = ""
    duration_ms: int = 0
    tool_calls: int = 0
    cost_usd_cents: float = 0.0


@dataclass(frozen=True)
class RunFailed(_BaseEvent):
    agent_name: str = ""
    error_type: str = ""
    error_message: str = ""
    duration_ms: int = 0


@dataclass(frozen=True)
class ThinkingStarted(_BaseEvent):
    """Extended-thinking block began (provider-side reasoning)."""

    budget_tokens: int = 0


@dataclass(frozen=True)
class ThinkingEnded(_BaseEvent):
    duration_ms: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class ToolInvoked(_BaseEvent):
    tool_name: str = ""
    tool_call_id: str = ""
    arguments_summary: str = ""  # short string, not full args


@dataclass(frozen=True)
class ToolReturned(_BaseEvent):
    tool_name: str = ""
    tool_call_id: str = ""
    success: bool = True
    duration_ms: int = 0
    error: str | None = None


@dataclass(frozen=True)
class TaskSpawned(_BaseEvent):
    """A child agent / sub-task was spawned from this run."""

    parent_run_id: str = ""
    child_run_id: str = ""
    child_agent: str = ""
    intent: str = ""
    depth: int = 1


@dataclass(frozen=True)
class TaskReturned(_BaseEvent):
    parent_run_id: str = ""
    child_run_id: str = ""
    child_agent: str = ""
    success: bool = True
    duration_ms: int = 0


@dataclass(frozen=True)
class CompactionTriggered(_BaseEvent):
    """Context was compacted because the next call would overflow.

    ``before_tokens`` and ``after_tokens`` are estimates produced by the
    compaction routine — not exact token counts.
    """

    before_tokens: int = 0
    after_tokens: int = 0
    kept_recent: int = 0
    reason: str = "context_overflow"


@dataclass(frozen=True)
class BudgetExhausted(_BaseEvent):
    """A run hit a budget limit (tool calls, cost, latency, tokens)."""

    dimension: str = ""  # "tool_calls" | "cost_usd" | "latency_ms" | "prompt_tokens"
    used: float = 0.0
    limit: float = 0.0


@dataclass(frozen=True)
class PlanRevised(_BaseEvent):
    """Plan-mode revised the plan (e.g. after critic feedback)."""

    revision: int = 0
    reason: str = ""


@dataclass(frozen=True)
class AggregationCompleted(_BaseEvent):
    """An aggregation strategy ran and wrote knowledge to a sink.

    Counterpart to :class:`CompactionTriggered`: compaction removes events to
    respect a budget, aggregation creates knowledge for future runs.
    """

    strategy: str = ""
    written_keys: int = 0
    summary_chars: int = 0
    reason: str = ""


@dataclass(frozen=True)
class AssumptionInvalidated(_BaseEvent):
    """A condition that justified a committed action no longer holds.

    Emitted when an observation contradicts an ``assumption_ref`` recorded on a
    :class:`~brain.kernel.contracts.MutationRef` at commit time (Wave 5A). The
    :class:`~brain.kernel.recovery_loop.RecoveryLoop` subscribes to this event
    and may run an in-window compensation for the affected mutation(s). The
    canonical example: a refund committed while ``order_not_shipped`` held, then
    a shipment event fires this with ``assumption_ref="order_not_shipped"``.
    """

    assumption_ref: str = ""
    subject_ref: str = ""
    reason: str = ""


AgentEvent = (
    RunStarted
    | RunCompleted
    | RunFailed
    | ThinkingStarted
    | ThinkingEnded
    | ToolInvoked
    | ToolReturned
    | TaskSpawned
    | TaskReturned
    | CompactionTriggered
    | BudgetExhausted
    | PlanRevised
    | AggregationCompleted
    | AssumptionInvalidated
)


Subscriber = Callable[[AgentEvent], None]
ErrorHandler = Callable[[BaseException, AgentEvent, Subscriber], None]


# ---------------------------------------------------------------------------
# EventBus
# ---------------------------------------------------------------------------


@dataclass
class Subscription:
    """Handle returned by :meth:`EventBus.subscribe`. Call ``cancel()`` to detach."""

    bus: "EventBus"
    subscriber: Subscriber
    event_types: tuple[type, ...] | None
    _cancelled: bool = False

    def cancel(self) -> None:
        if self._cancelled:
            return
        self.bus._unsubscribe(self)
        self._cancelled = True


class EventBus:
    """Synchronous, thread-safe pub/sub for :data:`AgentEvent` values.

    Subscribers can either receive *all* events (default) or filter by
    concrete event class via the ``event_types`` argument to ``subscribe``.
    Errors raised by a subscriber are routed to the ``error_handler`` (if
    supplied) and never propagate to the emitter.
    """

    def __init__(self, *, error_handler: ErrorHandler | None = None) -> None:
        self._subs: list[Subscription] = []
        self._lock = threading.Lock()
        self._error_handler = error_handler
        self._history: list[AgentEvent] = []
        self._record_history = False

    # ---- subscribe / unsubscribe -----------------------------------------

    def subscribe(
        self,
        subscriber: Subscriber,
        *,
        event_types: Iterable[type] | None = None,
    ) -> Subscription:
        """Attach *subscriber*. Returns a :class:`Subscription` you can cancel."""
        types_tuple: tuple[type, ...] | None
        types_tuple = tuple(event_types) if event_types else None
        sub = Subscription(bus=self, subscriber=subscriber, event_types=types_tuple)
        with self._lock:
            self._subs.append(sub)
        return sub

    def _unsubscribe(self, sub: Subscription) -> None:
        with self._lock:
            try:
                self._subs.remove(sub)
            except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass

    # ---- emit -------------------------------------------------------------

    def emit(self, event: AgentEvent) -> None:
        """Fan out *event* to every interested subscriber."""
        with self._lock:
            subs = list(self._subs)
            if self._record_history:
                self._history.append(event)
        for sub in subs:
            if sub.event_types is not None and not isinstance(event, sub.event_types):
                continue
            try:
                sub.subscriber(event)
            except BaseException as exc:  # noqa: BLE001 — subscriber isolation is intentional  # silent-ok: fail-soft, surface via metric/log elsewhere
                if self._error_handler is not None:
                    try:
                        self._error_handler(exc, event, sub.subscriber)
                    except BaseException:  # noqa: BLE001 — error handler must not break the bus  # silent-ok: fail-soft, surface via metric/log elsewhere
                        pass

    # ---- history (opt-in, mostly for tests) ------------------------------

    def enable_history(self) -> None:
        with self._lock:
            self._record_history = True

    def disable_history(self) -> None:
        with self._lock:
            self._record_history = False

    def history(self) -> list[AgentEvent]:
        with self._lock:
            return list(self._history)

    def clear_history(self) -> None:
        with self._lock:
            self._history.clear()

    # ---- context helper --------------------------------------------------

    def subscribed(
        self,
        subscriber: Subscriber,
        *,
        event_types: Iterable[type] | None = None,
    ) -> "_SubscribedCtx":
        """Context manager that subscribes on ``__enter__`` and cancels on exit."""
        return _SubscribedCtx(self, subscriber, event_types)

    # ---- introspection ---------------------------------------------------

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subs)


class _SubscribedCtx:
    def __init__(
        self,
        bus: EventBus,
        subscriber: Subscriber,
        event_types: Iterable[type] | None,
    ) -> None:
        self._bus = bus
        self._subscriber = subscriber
        self._event_types = event_types
        self._sub: Subscription | None = None

    def __enter__(self) -> Subscription:
        self._sub = self._bus.subscribe(self._subscriber, event_types=self._event_types)
        return self._sub

    def __exit__(self, *_exc: Any) -> None:
        if self._sub is not None:
            self._sub.cancel()
            self._sub = None
