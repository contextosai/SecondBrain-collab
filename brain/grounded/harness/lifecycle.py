"""Lifecycle hook interface for grounded reasoning plugins."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .trajectory import Trajectory, TrajectoryStep


class LifecycleHook:
    """Base class for lifecycle plugins.

    Hooks fire identically in eval, collection, and serving modes.
    """

    name: str = "base"

    def on_start(self, trajectory: Trajectory) -> None:
        """Called when a new trajectory begins."""

    def before_step(self, trajectory: Trajectory, step_index: int) -> dict[str, Any]:
        """Called before each reasoning step. Return overrides or empty dict."""
        return {}

    def after_step(self, trajectory: Trajectory, step: TrajectoryStep) -> None:
        """Called after each reasoning step completes."""

    def should_terminate(self, trajectory: Trajectory) -> str | None:
        """Return a termination reason string to stop, or None to continue."""
        return None

    def on_finish(self, trajectory: Trajectory) -> None:
        """Called when the trajectory finishes (before scoring)."""
