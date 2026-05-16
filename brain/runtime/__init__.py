"""Runtime contracts and shared execution models.

``RunContext`` now lives exclusively in :mod:`brain.kernel.run_context`.
Import it via ``from brain.kernel import RunContext``.
"""

from .compaction import (
    CompactionEntry,
    CompactionResult,
    Compactor,
    HeuristicCompactor,
    LLMCompactor,
    compact_history,
    estimate_tokens,
    with_compaction_retry,
)
from .contracts import DelegationBudget, ToolCallBudget, ToolResult
from .middleware import (
    RuntimeMiddleware,
    RuntimeMiddlewareManager,
    ToolMiddlewareContext,
    WorkflowStepMiddlewareContext,
)
from .quota import QuotaDecision, QuotaLedger, QuotaManager, QuotaPolicy, UsageBreakdown
from .session_env import (
    EnvStat,
    ExecResult,
    InMemorySessionEnv,
    LocalSessionEnv,
    SessionEnv,
    SessionEnvExecNotSupported,
    SessionEnvPathError,
    make_in_memory_env,
    make_local_env,
)
from .triggers import (
    BuildArtifact,
    BuildPlan,
    BuildTarget,
    TriggerKind,
    TriggerRegistry,
    TriggerSpec,
    TriggerValidationError,
    build_plan,
)
from .workspace_backend import (
    SessionWorkspaceBackend,
    WorkspaceBackend,
    WorkspaceEditResult,
    WorkspaceEntry,
    WorkspaceOperationError,
    WorkspacePathError,
    WorkspaceSearchMatch,
    WorkspaceSearchResult,
    WorkspaceWriteResult,
)
from .workspace_composite import CompositeWorkspaceBackend

__all__ = [
    "BuildArtifact",
    "BuildPlan",
    "BuildTarget",
    "CompactionEntry",
    "CompactionResult",
    "CompositeWorkspaceBackend",
    "Compactor",
    "DelegationBudget",
    "EnvStat",
    "ExecResult",
    "HeuristicCompactor",
    "InMemorySessionEnv",
    "LLMCompactor",
    "LocalSessionEnv",
    "QuotaDecision",
    "QuotaLedger",
    "QuotaManager",
    "QuotaPolicy",
    "RuntimeMiddleware",
    "RuntimeMiddlewareManager",
    "SessionEnv",
    "SessionEnvExecNotSupported",
    "SessionEnvPathError",
    "SessionWorkspaceBackend",
    "ToolCallBudget",
    "ToolMiddlewareContext",
    "ToolResult",
    "TriggerKind",
    "TriggerRegistry",
    "TriggerSpec",
    "TriggerValidationError",
    "UsageBreakdown",
    "WorkspaceBackend",
    "WorkspaceEditResult",
    "WorkspaceEntry",
    "WorkspaceOperationError",
    "WorkspacePathError",
    "WorkspaceSearchMatch",
    "WorkspaceSearchResult",
    "WorkspaceWriteResult",
    "WorkflowStepMiddlewareContext",
    "build_plan",
    "compact_history",
    "estimate_tokens",
    "make_in_memory_env",
    "make_local_env",
    "with_compaction_retry",
]
