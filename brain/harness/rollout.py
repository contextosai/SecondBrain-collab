"""Staged rollout — Phase 7 of the ContextOS harness.

A tiny in-process rollout shim that decides whether a run should land on
the new agent or its baseline.  Real deployments swap this for a
feature-flag service; the contract is the same:

* ``stage`` chooses among ``shadow / canary / partial / full``
* ``KillSwitch`` watches a filesystem sentinel — when present, every
  request is routed to the baseline regardless of stage / percentage
"""

from __future__ import annotations

import hashlib
import random
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class RolloutStage(str, Enum):
    SHADOW = "shadow"  # 0% live; agent runs alongside baseline for diff-only audits
    CANARY = "canary"  # small slice (default 5%)
    PARTIAL = "partial"  # 25% – 75%
    FULL = "full"  # 100%

    @property
    def default_percentage(self) -> float:
        return {
            RolloutStage.SHADOW: 0.0,
            RolloutStage.CANARY: 5.0,
            RolloutStage.PARTIAL: 50.0,
            RolloutStage.FULL: 100.0,
        }[self]


class KillSwitch(BaseModel):
    """Filesystem sentinel: if the path exists, route 100% to baseline."""

    path: Path

    model_config = {"arbitrary_types_allowed": True}

    def is_open(self) -> bool:
        return self.path.exists()

    def trip(self, reason: str = "") -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(reason or "tripped", encoding="utf-8")

    def reset(self) -> None:
        if self.path.exists():
            self.path.unlink()


class Rollout(BaseModel):
    """Routing decision: should we run the new agent for this request?"""

    intent: str = Field(min_length=1)
    stage: RolloutStage = RolloutStage.SHADOW
    percentage: float | None = None  # overrides stage default when set
    kill_switch: KillSwitch | None = None

    model_config = {"arbitrary_types_allowed": True}

    def effective_percentage(self) -> float:
        if self.percentage is not None:
            return max(0.0, min(100.0, float(self.percentage)))
        return self.stage.default_percentage

    def should_route_to_new(self, request_key: str | None = None) -> bool:
        """Return True iff this request should hit the new agent.

        When ``request_key`` is provided, routing is deterministic via a
        hash bucket — same key always lands on the same side.  Without a
        key we fall back to a random draw (useful for shadow audits).
        """
        if self.kill_switch is not None and self.kill_switch.is_open():
            return False
        pct = self.effective_percentage()
        if pct >= 100.0:
            return True
        if pct <= 0.0:
            # 0% (shadow or explicitly drained) — baseline serves the user.
            return False
        if request_key:
            bucket = (
                int(hashlib.sha256(request_key.encode("utf-8")).hexdigest(), 16) % 10_000
            ) / 100.0
            return bucket < pct
        return random.random() * 100.0 < pct

    def describe(self) -> dict[str, Any]:
        return {
            "intent": self.intent,
            "stage": self.stage.value,
            "percentage": self.effective_percentage(),
            "kill_switch_open": bool(self.kill_switch and self.kill_switch.is_open()),
        }


__all__ = ["KillSwitch", "Rollout", "RolloutStage"]
