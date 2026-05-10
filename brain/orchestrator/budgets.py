"""Run budget policies for orchestrator execution."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class BudgetPolicy:
    max_steps: int = 20
    max_latency_ms: int = 30000
    max_tool_calls: int = 50


@dataclass
class BudgetTracker:
    policy: BudgetPolicy
    steps: int = 0
    tool_calls: int = 0
    latency_ms: int = 0

    def on_step(self) -> None:
        self.steps += 1
        if self.steps > self.policy.max_steps:
            raise RuntimeError("Budget exceeded: max_steps")

    def on_tool_call(self, latency_ms: int) -> None:
        self.tool_calls += 1
        self.latency_ms += max(0, int(latency_ms))
        if self.tool_calls > self.policy.max_tool_calls:
            raise RuntimeError("Budget exceeded: max_tool_calls")
        if self.latency_ms > self.policy.max_latency_ms:
            raise RuntimeError("Budget exceeded: max_latency_ms")
