"""TurnRuntimeState — all per-turn mutable state in one explicit object.

Previously, AgentHarness carried per-turn mutable fields directly on the
instance (``_tool_results``, ``_tool_trace_states``, ``_tool_trace_lock``,
``_current_user_message``, ``_validation_repair_counts``).  This caused:
  - risk of cross-turn contamination if the lock wasn't held
  - invisible state footprint scattered across ``_start_turn`` resets
  - inability to test turn isolation without constructing a full harness

``TurnRuntimeState`` consolidates everything into one object created at the
start of each turn and discarded at the end.  The harness itself no longer
holds any mutable per-turn state — it becomes effectively immutable after
``__init__``.

Late-write protection:
  Once the turn deadline fires, ``close_writes()`` is called.  Any thread
  that completed its tool execution after the deadline checks
  ``is_accepting_writes()`` before appending to ``tool_results`` or logging.
  This prevents a timed-out tool from silently polluting the next turn.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

from brain.agent.turn_budget import TurnBudget

# ---------------------------------------------------------------------------
# Citation accumulator (extracted for clarity)
# ---------------------------------------------------------------------------


@dataclass
class CitationAccumulator:
    """Collects citations from tool outputs during a turn."""

    local: set[str] = field(default_factory=set)
    web: list[dict[str, Any]] = field(default_factory=list)
    rendered_paths: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Per-turn tool trace entry
# ---------------------------------------------------------------------------


@dataclass
class ToolTraceEntry:
    """Lightweight record of one tool invocation within a turn."""

    tool_name: str
    status: str  # "running" | "completed" | "timed_out" | "timed_out_late"
    trace_id: str
    latency_ms: int = 0
    retryable: bool = True


# ---------------------------------------------------------------------------
# TurnRuntimeState
# ---------------------------------------------------------------------------


@dataclass
class TurnRuntimeState:
    """All mutable state scoped to a single agent turn.

    Created by ``AgentHarness._start_turn()``; passed as an explicit
    parameter to every collaborator that needs to read or write turn data.

    Thread-safety:
      ``_trace_lock`` protects ``tool_trace``.  All other fields are only
      written from the main harness thread (or via the lock-protected trace
      API), so no additional locking is required.
    """

    session_id: str
    budget: TurnBudget

    # ----- Token accounting ---------------------------------------------------
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    cost_usd: float = 0.0
    usage_available: bool = True

    # ----- Citations -----------------------------------------------------------
    citations: CitationAccumulator = field(default_factory=CitationAccumulator)

    # ----- Tool tracking (protected by _trace_lock) ---------------------------
    tool_trace: dict[str, ToolTraceEntry] = field(default_factory=dict)
    _trace_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    # ----- Per-turn collections written only from main thread -----------------
    tool_results: list[dict[str, Any]] = field(default_factory=list)
    """Lightweight tool-call records used by ReflectionEngine."""

    blocked_tool_names: set[str] = field(default_factory=set)
    """Tools that produced a non-retryable failure this turn."""

    validation_repair_counts: dict[str, int] = field(default_factory=dict)
    """How many validation-repair attempts have been made per tool call id."""

    # ----- Context / prompt ---------------------------------------------------
    prompt_render_hash: str = ""
    """Per-turn render hash; computed in TurnPreparer.prepare(), not sticky."""

    context_was_compacted: bool = False

    # ----- Final outcome ------------------------------------------------------
    final_text: str = ""
    timed_out: bool = False
    terminal_reason: str = "end_turn"  # "end_turn" | "max_steps" | "timeout" | "cancelled"

    # ----- Per-iteration observability (one entry per LLM generate() call) ---
    iterations: list[dict[str, Any]] = field(default_factory=list)
    num_turns: int = 0  # total LLM round-trips

    # ----- Transport degradation (from ProviderChain / ProviderResult) -------
    degraded: bool = False
    degradation_reason: str = ""
    responding_provider: str = ""
    provider_failures: list[dict[str, str]] = field(default_factory=list)

    # ----- Permission/plan-mode denials -----------------------------------
    permission_denials: list[str] = field(default_factory=list)
    """Tool names that were denied by the user (plan mode) or a pre-hook this turn."""

    # ----- Governance decisions (one per gated tool call this turn) --------
    governance_decisions: list[dict[str, Any]] = field(default_factory=list)
    """Per-tool governance verdicts: tool, allowed, requires_confirmation,
    autonomy_mode, policy_decision_id, data_label."""

    # ----- Late-write gate ----------------------------------------------------
    _writes_open: bool = field(default=True, init=False, repr=False)
    _writes_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    # ------------------------------------------------------------------ #
    # Token helpers
    # ------------------------------------------------------------------ #

    def add_tokens(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
        cache_creation_tokens: int = 0,
        cost_usd: float = 0.0,
        usage_available: bool = True,
    ) -> None:
        """Accumulate token counts from a ProviderResult."""
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.cache_read_tokens += cache_read_tokens
        self.cache_creation_tokens += cache_creation_tokens
        self.cost_usd += max(0.0, float(cost_usd or 0.0))
        self.usage_available = self.usage_available and bool(usage_available)

    # ------------------------------------------------------------------ #
    # Tool trace (thread-safe)
    # ------------------------------------------------------------------ #

    def set_trace_running(self, trace_id: str, tool_name: str) -> None:
        with self._trace_lock:
            self.tool_trace[trace_id] = ToolTraceEntry(
                tool_name=tool_name, status="running", trace_id=trace_id
            )

    def mark_trace_timed_out(self, trace_id: str) -> None:
        """Called by the timeout thread; returns False if already timed out."""
        with self._trace_lock:
            entry = self.tool_trace.get(trace_id)
            if entry is None:
                return
            if entry.status == "running":
                self.tool_trace[trace_id] = ToolTraceEntry(
                    tool_name=entry.tool_name,
                    status="timed_out",
                    trace_id=trace_id,
                    latency_ms=entry.latency_ms,
                )

    def complete_trace(self, trace_id: str, *, latency_ms: int = 0, retryable: bool = True) -> bool:
        """Called by the executing thread when done.

        Returns True if the call should proceed with side-effects, False if
        it arrived late (after timeout was already registered).
        """
        with self._trace_lock:
            entry = self.tool_trace.get(trace_id)
            if entry is None:
                return True  # no entry → not tracked → allow
            if entry.status == "timed_out":
                # Arrived late — suppress side effects
                self.tool_trace[trace_id] = ToolTraceEntry(
                    tool_name=entry.tool_name,
                    status="timed_out_late",
                    trace_id=trace_id,
                    latency_ms=latency_ms,
                )
                return False
            self.tool_trace[trace_id] = ToolTraceEntry(
                tool_name=entry.tool_name,
                status="completed",
                trace_id=trace_id,
                latency_ms=latency_ms,
                retryable=retryable,
            )
            return True

    def is_timed_out_late(self, trace_id: str) -> bool:
        with self._trace_lock:
            entry = self.tool_trace.get(trace_id)
            return entry is not None and entry.status == "timed_out_late"

    # ------------------------------------------------------------------ #
    # Late-write gate (thread-safe)
    # ------------------------------------------------------------------ #

    def is_accepting_writes(self) -> bool:
        """False once the turn deadline has fired or close_writes() was called.

        Timed-out tool threads must check this before logging, appending to
        ``tool_results``, or any other per-turn side-effect.
        """
        with self._writes_lock:
            return self._writes_open

    def close_writes(self) -> None:
        """Permanently close the write gate for this turn.

        Called by the harness after the turn loop exits (normally or via
        timeout).  Any background thread that completes afterward will find
        the gate closed and suppress its side-effects.
        """
        with self._writes_lock:
            self._writes_open = False

    # ------------------------------------------------------------------ #
    # Validation repair
    # ------------------------------------------------------------------ #

    def increment_repair(self, call_id: str) -> int:
        """Increment and return the repair attempt count for *call_id*."""
        count = self.validation_repair_counts.get(call_id, 0) + 1
        self.validation_repair_counts[call_id] = count
        return count

    def repair_count(self, call_id: str) -> int:
        return self.validation_repair_counts.get(call_id, 0)

    # ------------------------------------------------------------------ #
    # Tool results (reflection feed)
    # ------------------------------------------------------------------ #

    def record_tool_result(
        self,
        tool_name: str,
        *,
        status: str,
        latency_ms: int,
        trace_id: str,
        retryable: bool = True,
    ) -> None:
        """Append a lightweight tool-call summary for the ReflectionEngine."""
        self.tool_results.append(
            {
                "tool_name": tool_name,
                "status": status,
                "latency_ms": latency_ms,
                "trace_id": trace_id,
                "retryable": retryable,
            }
        )
