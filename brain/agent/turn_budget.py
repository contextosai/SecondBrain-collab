"""TurnBudget — explicit resource envelope for a single agent turn.

Replaces the scattered ``remaining = self.timeout_s - elapsed`` pattern
throughout the harness.  Every collaborator receives the *same* TurnBudget
and can ask it for deadlines, check expiry, and claim allowances atomically.

Usage::

    budget = TurnBudget.create(timeout_s=60, max_steps=6)
    if budget.is_expired():
        ...
    step_ok = budget.claim_step()       # False when max_steps exhausted
    per_tool = budget.tool_deadline(45) # absolute deadline for one tool call

DeadlineToken is a lightweight cooperative-cancellation handle passed
into tool execution.  Tools that honour it can exit early; non-cooperative
tools are still bounded by the thread-level hard timeout, but their
*side-effects* after the deadline are suppressed by TurnRuntimeState.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field


@dataclass
class TurnBudget:
    """Resource envelope for one agent turn.

    All counters are protected by an internal lock so the budget is safe to
    share across parallel tool-execution threads.
    """

    # Absolute wall-clock deadline (time.perf_counter())
    deadline: float

    max_steps: int
    max_tool_calls: int
    max_reflections: int
    max_context_tokens: int

    # Mutable counters — always accessed via the public claim_* methods
    _steps: int = field(default=0, init=False, repr=False)
    _tool_calls: int = field(default=0, init=False, repr=False)
    _reflections: int = field(default=0, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    # ------------------------------------------------------------------ #
    # Factory
    # ------------------------------------------------------------------ #

    @classmethod
    def create(
        cls,
        timeout_s: float,
        max_steps: int = 6,
        max_tool_calls: int | None = None,
        max_reflections: int = 4,
        max_context_tokens: int = 200_000,
    ) -> "TurnBudget":
        """Create a budget with an absolute deadline ``timeout_s`` from now."""
        return cls(
            deadline=time.perf_counter() + timeout_s,
            max_steps=max_steps,
            max_tool_calls=max_tool_calls if max_tool_calls is not None else max_steps,
            max_reflections=max_reflections,
            max_context_tokens=max_context_tokens,
        )

    # ------------------------------------------------------------------ #
    # Deadline helpers
    # ------------------------------------------------------------------ #

    def remaining_s(self) -> float:
        """Seconds remaining before the turn deadline; 0 if already expired."""
        return max(0.0, self.deadline - time.perf_counter())

    def is_expired(self) -> bool:
        """True if the absolute deadline has passed."""
        return time.perf_counter() >= self.deadline

    def tool_deadline(self, cap_s: float) -> float:
        """Return the absolute deadline for a single tool call.

        This is ``min(turn_deadline, now + cap_s)`` — the earlier of the
        per-tool cap and the remaining turn budget.
        """
        return min(self.deadline, time.perf_counter() + cap_s)

    def per_tool_remaining_s(self, cap_s: float) -> float:
        """Seconds available for one tool call (capped by ``cap_s``)."""
        return min(cap_s, max(5.0, self.remaining_s()))

    # ------------------------------------------------------------------ #
    # Allowance claims (thread-safe)
    # ------------------------------------------------------------------ #

    def claim_step(self) -> bool:
        """Claim one step slot.  Returns False if the step budget is exhausted."""
        with self._lock:
            if self._steps >= self.max_steps:
                return False
            self._steps += 1
            return True

    def claim_tool_call(self) -> bool:
        """Claim one tool-call slot.  Returns False if exhausted."""
        with self._lock:
            if self._tool_calls >= self.max_tool_calls:
                return False
            self._tool_calls += 1
            return True

    def claim_reflection(self) -> bool:
        """Claim one reflection slot.  Returns False if exhausted."""
        with self._lock:
            if self._reflections >= self.max_reflections:
                return False
            self._reflections += 1
            return True

    # ------------------------------------------------------------------ #
    # Observability
    # ------------------------------------------------------------------ #

    def snapshot(self) -> dict:
        """Return a copy of the current budget state for logging/tracing."""
        with self._lock:
            return {
                "remaining_s": round(self.remaining_s(), 2),
                "expired": self.is_expired(),
                "steps_used": self._steps,
                "steps_max": self.max_steps,
                "tool_calls_used": self._tool_calls,
                "tool_calls_max": self.max_tool_calls,
                "reflections_used": self._reflections,
                "reflections_max": self.max_reflections,
            }


class DeadlineToken:
    """Cooperative cancellation handle for tool execution.

    Passed into ``BoundedToolExecutor.execute()`` so that well-behaved tools
    can check ``token.is_expired()`` and exit early without waiting for the
    hard thread timeout.

    A DeadlineToken becomes expired either when its wall-clock deadline
    passes or when ``cancel()`` is called explicitly (e.g. on turn timeout).

    Tools that do *not* cooperate are still bounded by the thread-level
    hard timeout; their side-effects are gated by
    ``TurnRuntimeState.is_accepting_writes()``.
    """

    __slots__ = ("_deadline", "_cancelled")

    def __init__(self, deadline: float) -> None:
        self._deadline = deadline
        self._cancelled = threading.Event()

    @classmethod
    def from_budget(cls, budget: TurnBudget, cap_s: float) -> "DeadlineToken":
        """Create a token from a TurnBudget with an additional per-call cap."""
        return cls(deadline=budget.tool_deadline(cap_s))

    def is_expired(self) -> bool:
        """True if the deadline has passed or the token was cancelled."""
        return self._cancelled.is_set() or time.perf_counter() >= self._deadline

    def cancel(self) -> None:
        """Signal that the operation should stop immediately."""
        self._cancelled.set()

    def remaining_s(self) -> float:
        """Seconds until expiry; 0 if already expired."""
        if self._cancelled.is_set():
            return 0.0
        return max(0.0, self._deadline - time.perf_counter())
