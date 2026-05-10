"""Tests that brain.agent_sdk re-exports runtime building blocks correctly."""

from __future__ import annotations

import brain.agent_sdk as sdk


def test_session_env_reexports_match_runtime() -> None:
    from brain.runtime import (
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

    assert sdk.SessionEnv is SessionEnv
    assert sdk.LocalSessionEnv is LocalSessionEnv
    assert sdk.InMemorySessionEnv is InMemorySessionEnv
    assert sdk.EnvStat is EnvStat
    assert sdk.ExecResult is ExecResult
    assert sdk.SessionEnvPathError is SessionEnvPathError
    assert sdk.SessionEnvExecNotSupported is SessionEnvExecNotSupported
    assert sdk.make_local_env is make_local_env
    assert sdk.make_in_memory_env is make_in_memory_env


def test_provider_overrides_reexports_match_providers() -> None:
    from brain.providers import (
        ProviderOverride,
        ProviderOverrides,
        ResolvedProviderSettings,
        resolve_provider_settings,
    )

    assert sdk.ProviderOverride is ProviderOverride
    assert sdk.ProviderOverrides is ProviderOverrides
    assert sdk.ResolvedProviderSettings is ResolvedProviderSettings
    assert sdk.resolve_provider_settings is resolve_provider_settings


def test_compaction_reexports_match_runtime() -> None:
    from brain.runtime import (
        CompactionEntry,
        CompactionResult,
        Compactor,
        HeuristicCompactor,
        LLMCompactor,
        compact_history,
        estimate_tokens,
        with_compaction_retry,
    )

    assert sdk.CompactionEntry is CompactionEntry
    assert sdk.CompactionResult is CompactionResult
    assert sdk.Compactor is Compactor
    assert sdk.HeuristicCompactor is HeuristicCompactor
    assert sdk.LLMCompactor is LLMCompactor
    assert sdk.compact_history is compact_history
    assert sdk.estimate_tokens is estimate_tokens
    assert sdk.with_compaction_retry is with_compaction_retry


def test_task_tool_reexports_match_agent_module() -> None:
    from brain.agent.task_tool import (
        TASK_TOOL_ID,
        TaskDelegationError,
        TaskDelegator,
        TaskExecutor,
        TaskRequest,
        TaskResult,
        register_task_tool,
    )

    assert sdk.TASK_TOOL_ID is TASK_TOOL_ID
    assert sdk.TaskDelegationError is TaskDelegationError
    assert sdk.TaskDelegator is TaskDelegator
    assert sdk.TaskExecutor is TaskExecutor
    assert sdk.TaskRequest is TaskRequest
    assert sdk.TaskResult is TaskResult
    assert sdk.register_task_tool is register_task_tool


def test_trigger_reexports_match_runtime() -> None:
    from brain.runtime import (
        BuildArtifact,
        BuildPlan,
        BuildTarget,
        TriggerKind,
        TriggerRegistry,
        TriggerSpec,
        TriggerValidationError,
        build_plan,
    )

    assert sdk.BuildArtifact is BuildArtifact
    assert sdk.BuildPlan is BuildPlan
    assert sdk.BuildTarget is BuildTarget
    assert sdk.TriggerKind is TriggerKind
    assert sdk.TriggerRegistry is TriggerRegistry
    assert sdk.TriggerSpec is TriggerSpec
    assert sdk.TriggerValidationError is TriggerValidationError
    assert sdk.build_plan is build_plan


def test_event_bus_reexports_match_kernel() -> None:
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

    assert sdk.AgentEvent is AgentEvent
    assert sdk.EventBus is EventBus
    assert sdk.Subscription is Subscription
    assert sdk.RunStarted is RunStarted
    assert sdk.RunCompleted is RunCompleted
    assert sdk.RunFailed is RunFailed
    assert sdk.ThinkingStarted is ThinkingStarted
    assert sdk.ThinkingEnded is ThinkingEnded
    assert sdk.ToolInvoked is ToolInvoked
    assert sdk.ToolReturned is ToolReturned
    assert sdk.TaskSpawned is TaskSpawned
    assert sdk.TaskReturned is TaskReturned
    assert sdk.CompactionTriggered is CompactionTriggered
    assert sdk.BudgetExhausted is BudgetExhausted
    assert sdk.PlanRevised is PlanRevised


def test_sdk_all_lists_runtime_building_blocks() -> None:
    expected = {
        # Session environment
        "SessionEnv",
        "LocalSessionEnv",
        "InMemorySessionEnv",
        "EnvStat",
        "ExecResult",
        "SessionEnvPathError",
        "SessionEnvExecNotSupported",
        "make_local_env",
        "make_in_memory_env",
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
        # Event bus
        "AgentEvent",
        "EventBus",
        "Subscription",
        "RunStarted",
        "RunCompleted",
        "RunFailed",
        "ThinkingStarted",
        "ThinkingEnded",
        "ToolInvoked",
        "ToolReturned",
        "TaskSpawned",
        "TaskReturned",
        "CompactionTriggered",
        "BudgetExhausted",
        "PlanRevised",
    }
    missing = expected - set(sdk.__all__)
    assert not missing, f"missing from sdk.__all__: {sorted(missing)}"


def test_sdk_runtime_building_blocks_compose_end_to_end() -> None:
    """Sanity: build the three abstractions through the SDK surface."""
    bus = sdk.EventBus()
    captured: list = []
    bus.subscribe(captured.append)
    bus.emit(sdk.RunStarted(run_id="r1", agent_name="planner"))
    bus.emit(sdk.ToolInvoked(run_id="r1", tool_name="search", tool_call_id="c1"))
    assert [type(e).__name__ for e in captured] == ["RunStarted", "ToolInvoked"]

    env = sdk.make_in_memory_env(seed_files=[("AGENTS.md", "hi")])
    assert env.read_file("AGENTS.md") == "hi"
    sub = env.scope("roles")
    sub.write_file("planner.md", "plan")
    assert env.read_file("roles/planner.md") == "plan"

    ov = sdk.ProviderOverrides()
    ov.set("openai", sdk.ProviderOverride(api_base="https://gw.local"))
    resolved = sdk.resolve_provider_settings(
        "openai", overrides=ov, env={"OPENAI_API_KEY": "sk-x"}
    )
    assert resolved.api_base == "https://gw.local"
    assert resolved.api_key == "sk-x"
