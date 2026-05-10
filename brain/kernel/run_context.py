"""RunContext — per-request state envelope for the SecondBrain Kernel.

Every agent run gets one RunContext, created at the entry point and threaded
through all kernel calls.  It carries the stable IDs, budgets, locale, and
safety flags for that specific request.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, TYPE_CHECKING
from uuid import uuid4

if TYPE_CHECKING:
    from brain.codebase.working_set import WorkingSet


def _default_working_set() -> "WorkingSet":
    from brain.codebase.working_set import WorkingSet

    return WorkingSet()


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class SafetyMode(str, Enum):
    NORMAL = "normal"
    SAFE = "safe"  # read-only + local-only tools
    STRICT = "strict"  # no external calls, maximal redaction


class LocaleCode(str, Enum):
    EN_US = "en-US"
    EN_IN = "en-IN"
    HI_IN = "hi-IN"


# ---------------------------------------------------------------------------
# Budget envelope
# ---------------------------------------------------------------------------


@dataclass
class RunBudget:
    """Resource budget for a single agent run.

    All accumulator mutations go through the atomic methods (``claim_tool_call``,
    ``add_latency``) which hold ``_lock`` — safe to call from multiple threads
    when parallel wave execution is active.
    """

    max_tool_calls: int = 20
    max_retries_per_tool: int = 3
    max_prompt_tokens: int = 4000
    max_latency_ms: int = 30_000
    max_cost_usd_cents: float = 10.0
    thinking_budget_tokens: int = 0  # 0 = disabled; >0 enables extended thinking

    # Runtime accumulators — mutate only via atomic methods below
    tool_calls_used: int = 0
    prompt_tokens_used: int = 0
    latency_ms_used: float = 0.0
    cost_usd_cents_used: float = 0.0

    # Internal lock — not serialised, not compared
    _lock: threading.Lock = field(
        default_factory=threading.Lock, repr=False, compare=False, hash=False
    )

    # ------------------------------------------------------------------
    # Atomic accumulator operations (thread-safe)
    # ------------------------------------------------------------------

    def claim_tool_call(self) -> bool:
        """Atomically check budget and claim one tool call.

        Returns ``True`` and increments ``tool_calls_used`` if a call is
        available.  Returns ``False`` (without mutating) if the budget is
        already exhausted.  This eliminates the TOCTOU race that arises when
        parallel wave steps all call ``remaining_tool_calls()`` then ``+= 1``
        separately.
        """
        with self._lock:
            if self.tool_calls_used >= self.max_tool_calls:
                return False
            self.tool_calls_used += 1
            return True

    def add_latency(self, ms: float) -> None:
        """Thread-safely add *ms* to ``latency_ms_used``."""
        with self._lock:
            self.latency_ms_used += ms

    def add_cost(self, usd_cents: float) -> None:
        """Thread-safely add *usd_cents* to ``cost_usd_cents_used``."""
        with self._lock:
            self.cost_usd_cents_used += usd_cents

    def add_prompt_tokens(self, n: int) -> None:
        """Thread-safely add *n* to ``prompt_tokens_used``."""
        with self._lock:
            self.prompt_tokens_used += n

    def cost_budget_exceeded(self) -> bool:
        """Return True if cost budget is exhausted."""
        with self._lock:
            return self.cost_usd_cents_used >= self.max_cost_usd_cents

    # ------------------------------------------------------------------
    # Read helpers (snapshot under lock for consistency)
    # ------------------------------------------------------------------

    def remaining_tool_calls(self) -> int:
        with self._lock:
            return max(0, self.max_tool_calls - self.tool_calls_used)

    def budget_exceeded(self) -> bool:
        with self._lock:
            return (
                self.tool_calls_used >= self.max_tool_calls
                or self.prompt_tokens_used >= self.max_prompt_tokens
                or self.latency_ms_used >= self.max_latency_ms
                or self.cost_usd_cents_used >= self.max_cost_usd_cents
            )

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "max_tool_calls": self.max_tool_calls,
                "max_prompt_tokens": self.max_prompt_tokens,
                "max_latency_ms": self.max_latency_ms,
                "max_cost_usd_cents": self.max_cost_usd_cents,
                "thinking_budget_tokens": self.thinking_budget_tokens,
                "tool_calls_used": self.tool_calls_used,
                "prompt_tokens_used": self.prompt_tokens_used,
                "latency_ms_used": self.latency_ms_used,
                "cost_usd_cents_used": self.cost_usd_cents_used,
            }


# ---------------------------------------------------------------------------
# RunContext
# ---------------------------------------------------------------------------


@dataclass
class RunContext:
    """Per-request state envelope.

    Created once at the entry point (CLI, REPL, API) and passed to every
    kernel call.  Immutable IDs, mutable budget accumulators.
    """

    # Stable identifiers
    run_id: str = field(default_factory=lambda: f"run_{uuid4().hex[:16]}")
    trace_id: str = field(default_factory=lambda: uuid4().hex)
    session_id: str = ""
    user_sid: str = ""

    # Request metadata
    agent_name: str = "default"
    intent: str = ""
    locale: LocaleCode = LocaleCode.EN_US

    # Safety + governance
    safety_mode: SafetyMode = SafetyMode.NORMAL

    # Caller/approval surface — consulted by the action gateway, policy engine,
    # and event log to decide consent, logging, and provider routing.
    actor: str = "agent"
    permission_mode: str = "ask"
    web_mode: str = "auto"
    workspace: str | None = None
    policy_profile: str | None = None
    provider: str | None = None
    model: str | None = None
    timeout_s: int | None = None

    # Budget
    budget: RunBudget = field(default_factory=RunBudget)

    # Working set — files and symbols touched during this run (codebase awareness).
    # Default-constructed lazily so kernel imports don't pull in brain.codebase.
    working_set: "WorkingSet" = field(default_factory=_default_working_set)

    # Timing
    started_at: float = field(default_factory=time.perf_counter)
    created_at_iso: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    # Arbitrary metadata for pass-through
    metadata: dict[str, Any] = field(default_factory=dict)

    # Internal: child span counter for nested tooling (lock keeps it thread-safe)
    _span_counter: int = field(default=0, repr=False)
    _span_lock: threading.Lock = field(
        default_factory=threading.Lock, repr=False, compare=False, hash=False
    )

    # -----------------------------------------------------------------------
    # Helpers
    # -----------------------------------------------------------------------

    def elapsed_ms(self) -> float:
        return (time.perf_counter() - self.started_at) * 1000

    def next_span_id(self) -> str:
        with self._span_lock:
            self._span_counter += 1
            n = self._span_counter
        return f"{self.trace_id[:8]}_s{n:04d}"

    def is_safe_mode(self) -> bool:
        return self.safety_mode in (SafetyMode.SAFE, SafetyMode.STRICT)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "trace_id": self.trace_id,
            "session_id": self.session_id,
            "user_sid": self.user_sid,
            "agent_name": self.agent_name,
            "intent": self.intent,
            "locale": self.locale.value,
            "safety_mode": self.safety_mode.value,
            "actor": self.actor,
            "permission_mode": self.permission_mode,
            "web_mode": self.web_mode,
            "workspace": self.workspace,
            "policy_profile": self.policy_profile,
            "provider": self.provider,
            "model": self.model,
            "timeout_s": self.timeout_s,
            "budget": self.budget.to_dict(),
            "working_set": self.working_set.to_dict(),
            "created_at_iso": self.created_at_iso,
            "elapsed_ms": self.elapsed_ms(),
            "metadata": self.metadata,
        }

    @classmethod
    def create(
        cls,
        *,
        agent_name: str = "default",
        intent: str = "",
        user_sid: str = "",
        session_id: str = "",
        safety_mode: SafetyMode = SafetyMode.NORMAL,
        budget: RunBudget | None = None,
        locale: LocaleCode = LocaleCode.EN_US,
        metadata: dict[str, Any] | None = None,
    ) -> "RunContext":
        """Factory method with sensible defaults."""
        return cls(
            agent_name=agent_name,
            intent=intent,
            user_sid=user_sid,
            session_id=session_id,
            safety_mode=safety_mode,
            budget=budget or RunBudget(),
            locale=locale,
            metadata=metadata or {},
        )
