"""SecondBrain Kernel — stable OS-layer for agents.

The kernel provides:
- RunContext     : per-request state (IDs, budgets, locale, safety mode)
- ToolSpec/Result: governed, typed tool contracts
- ToolRegistry   : central catalog of tools
- ToolExecutor   : policy-enforced, traced, retrying execution
- ToolPolicy     : permission rules (safe-mode, allowlists, blocklists)
- MemoryBundle   : three-tier memory (working / episodic / durable)

Usage::

    from brain.kernel import RunContext, ToolExecutor, ToolRegistry, MemoryBundle
    from brain.kernel.tooling import ToolPolicy

    ctx = RunContext.create(agent_name="travel", intent="plan trip to Paris")
    registry = ToolRegistry()
    executor = ToolExecutor(registry, policy=ToolPolicy.normal())
    memory = MemoryBundle.create(trace_id=ctx.trace_id)
"""

from .contracts import (
    AgentCapabilities,
    CompiledContextItem,
    SafetyClass,
    ToolArgSchema,
    ToolErrorCode,
    ToolProvenance,
    ToolResult,
    ToolSpec,
)
from .events import (
    AgentEvent,
    AggregationCompleted,
    BudgetExhausted,
    CompactionTriggered,
    EventBus,
    PlanRevised,
    RunCompleted,
    RunFailed,
    RunStarted,
    Subscription,
    TaskReturned,
    TaskSpawned,
    ThinkingEnded,
    ThinkingStarted,
    ToolInvoked,
    ToolReturned,
)
from .hook_registry import HookRegistry, get_hook_registry
from .hooks import (
    AuditLogHook,
    DestructiveCommandBlockerHook,
    MemoryWriteValidationHook,
    PostToolHook,
    PreToolHook,
    RateLimitHook,
    SecretScanHook,
)
from .aggregate import (
    AggregateOutcome,
    AggregateStrategy,
    AggregateTrigger,
    Aggregator,
    ConversationSummaryAggregate,
    InMemoryKnowledgeSink,
    KnowledgeSink,
    WorkingMemoryAggregate,
)
from .compaction import (
    CompactionDecision,
    Compactor,
    CompactStrategy,
    CompactTrigger,
    SummarizeStrategy,
    Summarizer,
    TailWindowStrategy,
)
from .memory import DurableMemory, EpisodicMemory, MemoryBundle, MemoryEntry, WorkingMemory
from .policies import (
    ChatMessage,
    MessagePolicy,
    PolicyChain,
    PolicyContext,
    PolicyDecision,
    SlidingWindowPolicy,
    SystemPreservePolicy,
    TokenBudgetPolicy,
    ToolPairingPolicy,
)
from .run_context import LocaleCode, RunBudget, RunContext, SafetyMode
from .tooling import (
    PolicyAction,
    ToolExecutor,
    ToolPolicy,
    ToolRegistry,
    register_bootstrap_hook,
    required_identity_scopes_for_tool,
)
from .tooling.registry import get_default_registry

__all__ = [
    # Run context
    "RunContext",
    "RunBudget",
    "SafetyMode",
    "LocaleCode",
    # Contracts
    "ToolSpec",
    "ToolResult",
    "ToolErrorCode",
    "ToolProvenance",
    "ToolArgSchema",
    "SafetyClass",
    "CompiledContextItem",
    "AgentCapabilities",
    # Memory
    "WorkingMemory",
    "EpisodicMemory",
    "DurableMemory",
    "MemoryBundle",
    "MemoryEntry",
    # Tooling
    "ToolRegistry",
    "register_bootstrap_hook",
    "ToolExecutor",
    "ToolPolicy",
    "PolicyAction",
    "required_identity_scopes_for_tool",
    "get_default_registry",
    # Hooks
    "PreToolHook",
    "PostToolHook",
    "AuditLogHook",
    "DestructiveCommandBlockerHook",
    "MemoryWriteValidationHook",
    "RateLimitHook",
    "SecretScanHook",
    "HookRegistry",
    "get_hook_registry",
    # Events
    "AgentEvent",
    "BudgetExhausted",
    "CompactionTriggered",
    "EventBus",
    "PlanRevised",
    "RunCompleted",
    "RunFailed",
    "RunStarted",
    "Subscription",
    "TaskReturned",
    "TaskSpawned",
    "ThinkingEnded",
    "ThinkingStarted",
    "ToolInvoked",
    "ToolReturned",
    # Context policies
    "ChatMessage",
    "MessagePolicy",
    "PolicyChain",
    "PolicyContext",
    "PolicyDecision",
    "SlidingWindowPolicy",
    "SystemPreservePolicy",
    "TokenBudgetPolicy",
    "ToolPairingPolicy",
    # Compaction
    "CompactStrategy",
    "CompactTrigger",
    "Compactor",
    "CompactionDecision",
    "Summarizer",
    "SummarizeStrategy",
    "TailWindowStrategy",
    # Aggregation
    "AggregateOutcome",
    "AggregateStrategy",
    "AggregateTrigger",
    "Aggregator",
    "AggregationCompleted",
    "ConversationSummaryAggregate",
    "InMemoryKnowledgeSink",
    "KnowledgeSink",
    "WorkingMemoryAggregate",
]
