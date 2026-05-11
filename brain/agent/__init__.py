"""Agent harness package.

This package is open-source and supported for contributors, but much of it
should still be treated as advanced runtime internals rather than a stable
public API. Prefer ``brain.sdk`` and ``brain.patterns`` for public-first
integration surfaces.
"""

from .adk_builder import (
    ADKAgentBlueprint,
    ADKAgentBuilder,
    ADKRoleSpec,
    ADKScaffoldResult,
    ADKStageSpec,
    adk_builder_runtime_available,
)
from .callbacks import (
    AgentCallbacks,
    CompositeCallbacks,
    LoggingCallbacks,
    NullCallbacks,
    TerminalCallbacks,
)
from .harness import AgentHarness, TurnResult
from .lanes import Lane, LaneConfig, LaneManager, LanePriority
from .retry import RetryConfig, RetryState, retry_with_backoff
from .subagent import (
    SubAgentConfig,
    SubAgentHandle,
    SubAgentRegistry,
    SubAgentResult,
    SubAgentStatus,
)
from .subagent_orchestrator import (
    OrchestratedSubAgent,
    OrchestratedTeamResult,
    SubAgentOrchestrator,
)
from .thinking import (
    ReflectionResult,
    ThinkingConfig,
    ThinkingManager,
    ThinkLevel,
)
from .tools import AgentToolRegistry

__all__ = [
    # Core harness
    "AgentHarness",
    "TurnResult",
    "AgentToolRegistry",
    "ADKAgentBuilder",
    "ADKAgentBlueprint",
    "ADKRoleSpec",
    "ADKScaffoldResult",
    "ADKStageSpec",
    "adk_builder_runtime_available",
    # Callbacks
    "AgentCallbacks",
    "NullCallbacks",
    "TerminalCallbacks",
    "CompositeCallbacks",
    "LoggingCallbacks",
    # Thinking
    "ThinkLevel",
    "ThinkingConfig",
    "ThinkingManager",
    "ReflectionResult",
    # Sub-agents
    "SubAgentConfig",
    "SubAgentHandle",
    "SubAgentRegistry",
    "SubAgentResult",
    "SubAgentStatus",
    "OrchestratedSubAgent",
    "OrchestratedTeamResult",
    "SubAgentOrchestrator",
    # Lanes
    "Lane",
    "LaneManager",
    "LaneConfig",
    "LanePriority",
    # Retry
    "RetryConfig",
    "RetryState",
    "retry_with_backoff",
]
