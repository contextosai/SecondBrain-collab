"""SecondBrain Agent SDK wrapper.

Wraps ``claude_agent_sdk.query()`` with SecondBrain context injection,
MCP server auto-wiring, cost tracking, and session persistence.

Usage::

    from brain.agent_sdk import SecondBrainRunner

    runner = SecondBrainRunner()
    result = runner.run_sync("Summarise all open loops in my vault")
    print(result.text)

Async::

    async for msg in runner.stream("Research quantum computing notes"):
        print(msg)

The SDK also re-exports three runtime building blocks for callers that want
to compose them with their own tooling:

* :class:`SessionEnv` (+ ``LocalSessionEnv``, ``InMemorySessionEnv``) — bounded
  filesystem + exec abstraction for sandboxed agent runs.
* :class:`ProviderOverride` / :class:`ProviderOverrides` — per-runtime endpoint,
  header, credential, and model overrides resolved without mutating env.
* :class:`EventBus` (+ lifecycle event dataclasses) — typed pub/sub stream of
  agent-run events for dashboards, journals, and audit consumers.
"""

from brain.agent.task_tool import (
    TASK_TOOL_ID,
    TaskDelegationError,
    TaskDelegator,
    TaskExecutor,
    TaskRequest,
    TaskResult,
    register_task_tool,
)
from brain.kernel import (
    AgentEvent,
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
from brain.providers import (
    ProviderOverride,
    ProviderOverrides,
    ResolvedProviderSettings,
    resolve_provider_settings,
)

# Runtime building blocks (re-exported for SDK ergonomics).
from brain.runtime import (
    BuildArtifact,
    BuildPlan,
    BuildTarget,
    CompactionEntry,
    CompactionResult,
    Compactor,
    EnvStat,
    ExecResult,
    HeuristicCompactor,
    InMemorySessionEnv,
    LLMCompactor,
    LocalSessionEnv,
    SessionEnv,
    SessionEnvExecNotSupported,
    SessionEnvPathError,
    TriggerKind,
    TriggerRegistry,
    TriggerSpec,
    TriggerValidationError,
    build_plan,
    compact_history,
    estimate_tokens,
    make_in_memory_env,
    make_local_env,
    with_compaction_retry,
)

from .agents import load_claude_md_agents
from .configs import coding_config, readonly_config, research_config
from .hooks import (
    content_safety_hook,
    default_hook_matchers,
    event_log_hook,
    merge_hooks,
    vault_audit_hook,
)
from .runner import SecondBrainRunner, SecondBrainRunResult

__all__ = [
    # Runner
    "SecondBrainRunner",
    "SecondBrainRunResult",
    # Configs
    "readonly_config",
    "research_config",
    "coding_config",
    # Hooks
    "event_log_hook",
    "vault_audit_hook",
    "content_safety_hook",
    "default_hook_matchers",
    "merge_hooks",
    # Agents
    "load_claude_md_agents",
    # Session environment
    "EnvStat",
    "ExecResult",
    "InMemorySessionEnv",
    "LocalSessionEnv",
    "SessionEnv",
    "SessionEnvExecNotSupported",
    "SessionEnvPathError",
    "make_in_memory_env",
    "make_local_env",
    # Context compaction
    "CompactionEntry",
    "CompactionResult",
    "Compactor",
    "HeuristicCompactor",
    "LLMCompactor",
    "compact_history",
    "estimate_tokens",
    "with_compaction_retry",
    # Task delegation tool
    "TASK_TOOL_ID",
    "TaskDelegationError",
    "TaskDelegator",
    "TaskExecutor",
    "TaskRequest",
    "TaskResult",
    "register_task_tool",
    # Declarative triggers + build plan
    "BuildArtifact",
    "BuildPlan",
    "BuildTarget",
    "TriggerKind",
    "TriggerRegistry",
    "TriggerSpec",
    "TriggerValidationError",
    "build_plan",
    # Provider overrides
    "ProviderOverride",
    "ProviderOverrides",
    "ResolvedProviderSettings",
    "resolve_provider_settings",
    # Agent event bus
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
]
