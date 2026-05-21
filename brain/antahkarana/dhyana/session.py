"""Dharana/Dhyana focus discipline with interrupt buffering.

``DhyanaLayer`` remains the compatibility class name and ``LayerID.DHYANA``
remains the persisted id. Operator-facing docs describe this responsibility as
Dharana/Dhyana focus control.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Impression, Impulse, LayerID


@dataclass
class DhyanaSession:
    """A timed focus-lock session that buffers non-urgent interrupts."""

    topic: str
    duration_minutes: int
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    context_lock: list[str] = field(default_factory=list)
    interrupt_buffer: list[Impulse] = field(default_factory=list)
    active: bool = True

    def remaining_minutes(self) -> float:
        elapsed = (datetime.now(timezone.utc) - self.started_at).total_seconds() / 60
        return max(0, self.duration_minutes - elapsed)

    def is_expired(self) -> bool:
        return self.remaining_minutes() <= 0

    def buffer_interrupt(self, impulse: Impulse) -> None:
        self.interrupt_buffer.append(impulse)

    def end(self) -> list[Impulse]:
        self.active = False
        buffered = list(self.interrupt_buffer)
        self.interrupt_buffer.clear()
        return buffered

    def to_dict(self) -> dict[str, Any]:
        return {
            "topic": self.topic,
            "duration_minutes": self.duration_minutes,
            "started_at": self.started_at.isoformat(),
            "active": self.active,
            "remaining_minutes": round(self.remaining_minutes(), 1),
            "buffered_interrupts": len(self.interrupt_buffer),
        }


class DhyanaLayer:
    """Dharana/Dhyana layer that buffers low-priority impulses during focus."""

    layer_id: LayerID = LayerID.DHYANA

    def __init__(self, config: AntahkaranaConfig) -> None:
        self._config = config
        self.session: DhyanaSession | None = None

    # ------------------------------------------------------------------
    # Session management
    # ------------------------------------------------------------------

    def start(self, topic: str, duration_minutes: int) -> DhyanaSession:
        """Begin a new focus session."""
        self.session = DhyanaSession(topic=topic, duration_minutes=duration_minutes)
        return self.session

    def end(self) -> list[Impulse]:
        """End the current session and return buffered interrupts."""
        if self.session is None:
            return []
        return self.session.end()

    # ------------------------------------------------------------------
    # LayerHandler protocol
    # ------------------------------------------------------------------

    def handle(self, impulse: Impulse, ctx: Any = None) -> Impression:
        """Process an impulse through the Dharana/Dhyana focus gate."""
        # No active session — passthrough
        if self.session is None:
            return Impression(
                impulse_id=impulse.impulse_id,
                layer=self.layer_id,
                outcome="accepted",
                residue={"session": None},
                confidence=0.7,
            )

        # Session expired — auto-end and passthrough
        if self.session.is_expired():
            buffered = self.session.end()
            self.session = None
            return Impression(
                impulse_id=impulse.impulse_id,
                layer=self.layer_id,
                outcome="accepted",
                residue={"session_expired": True, "released_interrupts": len(buffered)},
                confidence=0.7,
            )

        # Active session — check priority
        if self.session.active and impulse.priority < 0.9:
            self.session.buffer_interrupt(impulse)
            return Impression(
                impulse_id=impulse.impulse_id,
                layer=self.layer_id,
                outcome="deferred",
                residue={"reason": "focus_active", "topic": self.session.topic},
                confidence=0.6,
            )

        # Urgent impulse — allow through
        return Impression(
            impulse_id=impulse.impulse_id,
            layer=self.layer_id,
            outcome="accepted",
            residue={"urgent_passthrough": True, "topic": self.session.topic},
            confidence=0.9,
        )

    def health(self) -> dict[str, Any]:
        """Return health/status information for the Dharana/Dhyana layer."""
        return {
            "session_active": self.session is not None and self.session.active,
            "session": self.session.to_dict() if self.session else None,
        }
