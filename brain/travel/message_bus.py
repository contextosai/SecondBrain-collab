"""AgentMessageBus — lightweight publish/subscribe for inter-agent communication.

Replaces the frozen ``prior_results`` snapshot pattern where agents share
findings via a dict that is never updated after the snapshot is taken.

Usage::

    bus = AgentMessageBus()
    bus.publish("flight_researcher", {"flights": [...], "source": "flights_mcp"})

    # Another agent can subscribe and read live data:
    flights_data = bus.latest("flight_researcher")
    all_hotel_msgs = bus.history("hotel_researcher")

Wire-up in CognitiveTravelCoordinator::

    coordinator = CognitiveTravelCoordinator(message_bus=AgentMessageBus())

The coordinator injects the bus into each ``SubAgentContext`` before
dispatching, so agents can read peer results as they complete (not just
from the frozen snapshot they receive on construction).
"""

from __future__ import annotations

import threading
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable


@dataclass
class AgentMessage:
    """A single message published by an agent."""

    agent_name: str
    topic: str  # defaults to agent_name; allows multi-topic per agent
    payload: dict[str, Any]
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent_name": self.agent_name,
            "topic": self.topic,
            "payload": self.payload,
            "timestamp": self.timestamp,
        }


class AgentMessageBus:
    """Thread-safe in-process publish/subscribe message bus.

    All messages are keyed by *topic* (typically the agent name).
    Subscribers receive a callback when new messages arrive on their topic.
    Callers can also poll synchronously via ``latest()`` / ``history()``.
    """

    def __init__(self) -> None:
        self._lock: threading.Lock = threading.Lock()
        # topic → ordered list of messages
        self._store: dict[str, list[AgentMessage]] = defaultdict(list)
        # topic → list of subscriber callbacks
        self._subscribers: dict[str, list[Callable[[AgentMessage], None]]] = defaultdict(list)

    # ── Publish ──────────────────────────────────────────────────────

    def publish(
        self,
        agent_name: str,
        payload: dict[str, Any],
        *,
        topic: str = "",
    ) -> AgentMessage:
        """Publish a message from *agent_name* to *topic* (defaults to agent_name).

        Notifies all subscribers registered for that topic.
        Returns the created ``AgentMessage``.
        """
        topic = topic or agent_name
        msg = AgentMessage(agent_name=agent_name, topic=topic, payload=payload)
        with self._lock:
            self._store[topic].append(msg)
            callbacks = list(self._subscribers.get(topic, []))

        # Notify outside the lock to avoid deadlock
        for cb in callbacks:
            try:
                cb(msg)
            except Exception:
                pass  # subscribers must not crash the bus

        return msg

    # ── Subscribe ─────────────────────────────────────────────────────

    def subscribe(
        self,
        topic: str,
        callback: Callable[[AgentMessage], None],
    ) -> None:
        """Register *callback* to be called whenever a message is published on *topic*."""
        with self._lock:
            self._subscribers[topic].append(callback)

    def unsubscribe(self, topic: str, callback: Callable[[AgentMessage], None]) -> bool:
        """Remove *callback* from *topic*'s subscriber list. Returns True if removed."""
        with self._lock:
            subs = self._subscribers.get(topic, [])
            try:
                subs.remove(callback)
                return True
            except ValueError:
                return False

    # ── Read ──────────────────────────────────────────────────────────

    def latest(self, topic: str) -> dict[str, Any] | None:
        """Return the payload of the most recent message on *topic*, or None."""
        with self._lock:
            messages = self._store.get(topic)
        if not messages:
            return None
        return messages[-1].payload

    def history(self, topic: str) -> list[AgentMessage]:
        """Return all messages published on *topic* (oldest first)."""
        with self._lock:
            return list(self._store.get(topic, []))

    def all_topics(self) -> list[str]:
        """Return a list of all topics that have received at least one message."""
        with self._lock:
            return list(self._store.keys())

    def snapshot(self) -> dict[str, dict[str, Any]]:
        """Return a {topic: latest_payload} snapshot — mirrors the old prior_results shape.

        Useful for backward-compatibility when code still expects a plain dict.
        """
        with self._lock:
            return {
                topic: messages[-1].payload for topic, messages in self._store.items() if messages
            }

    def clear(self) -> None:
        """Remove all stored messages and subscribers (useful between test runs)."""
        with self._lock:
            self._store.clear()
            self._subscribers.clear()
