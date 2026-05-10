"""Prana — bridge to kernel RunBudget for real budget tracking."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class BudgetSnapshot:
    """Current budget state from the kernel."""

    tool_calls_used: int = 0
    tool_calls_max: int = 0
    budget_exceeded: bool = False
    total_latency_ms: float = 0.0


class BudgetBridge:
    """Connect Prana energy management to kernel RunBudget.

    If no kernel context is available, returns a permissive default.
    """

    def __init__(self, kernel_ctx: Any = None) -> None:
        self._ctx = kernel_ctx

    def set_context(self, kernel_ctx: Any) -> None:
        self._ctx = kernel_ctx

    def snapshot(self) -> BudgetSnapshot:
        if self._ctx is None:
            return BudgetSnapshot()

        budget = getattr(self._ctx, "budget", None)
        if budget is None:
            return BudgetSnapshot()

        used = getattr(budget, "tool_calls_used", 0)
        max_calls = getattr(budget, "max_tool_calls", 0)
        exceeded = getattr(budget, "exceeded", False)
        if callable(exceeded):
            exceeded = exceeded()
        latency = getattr(budget, "total_latency_ms", 0.0)

        return BudgetSnapshot(
            tool_calls_used=used,
            tool_calls_max=max_calls,
            budget_exceeded=bool(exceeded),
            total_latency_ms=latency,
        )

    def has_budget(self) -> bool:
        """Return True if there is budget remaining (or no budget tracking)."""
        snap = self.snapshot()
        return not snap.budget_exceeded
