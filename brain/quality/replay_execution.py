"""Executable replay adapters for quality replay cases."""

from __future__ import annotations

from pathlib import Path

from .models import QualityReplayCase
from .replay_core import (
    ReplayAdapter,
    ReplayAdapterRegistry,
    ReplayExecutionRequest,
    ReplayExecutionResult,
)
from .replay_environment import EnvironmentEpisodeReplayAdapter
from .replay_grounded import GroundedTrajectoryReplayAdapter
from .replay_prompt import RuntimePromptReplayAdapter
from .replay_retrieval import RetrievalReplayAdapter
from .replay_traces import DecisionTraceReplayAdapter


def execute_replay_case(
    replay_case: QualityReplayCase,
    *,
    work_db_path: Path,
    registry: ReplayAdapterRegistry | None = None,
    repo_root: Path | None = None,
) -> ReplayExecutionResult:
    """Execute ``replay_case`` through the best available adapter."""
    request = ReplayExecutionRequest(
        replay_case=replay_case,
        work_db_path=work_db_path,
        repo_root=repo_root or Path.cwd(),
    )
    return (registry or DEFAULT_REPLAY_ADAPTER_REGISTRY).execute(request)


DEFAULT_REPLAY_ADAPTER_REGISTRY = ReplayAdapterRegistry(
    [
        RuntimePromptReplayAdapter(),
        RetrievalReplayAdapter(),
        EnvironmentEpisodeReplayAdapter(),
        GroundedTrajectoryReplayAdapter(),
        DecisionTraceReplayAdapter(),
    ]
)


__all__ = [
    "DEFAULT_REPLAY_ADAPTER_REGISTRY",
    "ReplayAdapter",
    "ReplayAdapterRegistry",
    "ReplayExecutionRequest",
    "ReplayExecutionResult",
    "execute_replay_case",
]
