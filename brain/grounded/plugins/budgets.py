"""Budget and termination plugins for grounded reasoning."""

from __future__ import annotations

from brain.grounded.harness.lifecycle import LifecycleHook
from brain.grounded.harness.trajectory import Trajectory


class StepBudgetPlugin(LifecycleHook):
    """Terminate when step count exceeds budget."""

    name = "step_budget"

    def __init__(self, max_steps: int = 10):
        self.max_steps = max_steps

    def should_terminate(self, trajectory: Trajectory) -> str | None:
        if len(trajectory.steps) >= self.max_steps:
            return f"step_budget_exceeded ({self.max_steps})"
        return None


class ToolBudgetPlugin(LifecycleHook):
    """Terminate when retrieval count exceeds budget."""

    name = "tool_budget"

    def __init__(self, max_retrievals: int = 5):
        self.max_retrievals = max_retrievals

    def should_terminate(self, trajectory: Trajectory) -> str | None:
        if trajectory.search_count() >= self.max_retrievals:
            return f"tool_budget_exceeded ({self.max_retrievals})"
        return None


class TerminationPlugin(LifecycleHook):
    """Composite termination: stops on any of step, tool, or token budget."""

    name = "termination"

    def __init__(
        self,
        *,
        max_steps: int = 10,
        max_retrievals: int = 5,
        max_tokens: int = 0,
    ):
        self.max_steps = max_steps
        self.max_retrievals = max_retrievals
        self.max_tokens = max_tokens

    def should_terminate(self, trajectory: Trajectory) -> str | None:
        if len(trajectory.steps) >= self.max_steps:
            return f"max_steps ({self.max_steps})"
        if trajectory.search_count() >= self.max_retrievals:
            return f"max_retrievals ({self.max_retrievals})"
        if self.max_tokens > 0:
            total = (
                trajectory.total_input_tokens
                + trajectory.total_output_tokens
                + trajectory.total_retrieval_tokens
            )
            if total >= self.max_tokens:
                return f"max_tokens ({self.max_tokens})"
        return None
