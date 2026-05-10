"""Agent profile tests for tools and CLI wiring."""

from __future__ import annotations
import pytest

import time
from unittest.mock import Mock

from typer.testing import CliRunner

from brain.agent.subagent import SubAgentResult, SubAgentStatus
from brain.agent.tools import AgentToolRegistry
from brain.cli import app
from brain.config import get_settings
from brain.policies import PermissionMode
from brain.retrieve.hybrid import SearchResult
from brain.kernel import RunContext
from brain.runtime import DelegationBudget, ToolCallBudget
from brain.state import run_migrations

pytestmark = [pytest.mark.integration]


runner = CliRunner()


class _DummySubAgentHandle:
    def __init__(self, agent_id: str):
        self.agent_id = agent_id
        self.status = SubAgentStatus.RUNNING


class _DummySubAgentRegistry:
    def __init__(self):
        self.last_config = None
        self.spawned_configs = []
        self._counter = 0
        self._results = {}
        self._configs = {}
        self.cancelled = set()

    def spawn(self, config, harness_factory):
        _ = harness_factory
        self.last_config = config
        self.spawned_configs.append(config)
        self._counter += 1
        agent_id = f"subagent_test{self._counter:03d}"
        self._configs[agent_id] = config
        self._results[agent_id] = SubAgentResult(
            agent_id=agent_id,
            status=SubAgentStatus.COMPLETED,
            output={
                "planner": "Plan: step 1, step 2",
                "research": "Research: key fact A, key fact B",
                "critic": "Critic: main risk and recommendation",
            }.get(config.agent_type, f"{config.agent_type} complete"),
        )
        return _DummySubAgentHandle(agent_id=agent_id)

    def wait(self, agent_id, timeout=None):
        _ = timeout
        return self._results[agent_id]

    def describe(self, agent_id, *, wait=False, timeout=None):
        if wait:
            result = self.wait(agent_id, timeout=timeout)
        else:
            result = self._results.get(agent_id)
        if result is None:
            return None
        config = self._configs.get(agent_id) or self.last_config
        return {
            "agent_id": agent_id,
            "status": result.status.value,
            "config": config.to_summary_dict() if config is not None else {},
            "output": result.output,
            "error": result.error,
            "duration_ms": result.duration_ms,
        }

    def list(self, *, active_only=False, status=None):
        items = []
        normalized = str(status or "").strip().lower() or None
        for agent_id, result in self._results.items():
            if active_only and result.status != SubAgentStatus.RUNNING:
                continue
            payload = self.describe(agent_id)
            if payload is None:
                continue
            if normalized and payload["status"] != normalized:
                continue
            items.append(payload)
        return items

    def cancel(self, agent_id):
        if agent_id not in self._results:
            return False
        self.cancelled.add(agent_id)
        self._results[agent_id] = SubAgentResult(
            agent_id=agent_id,
            status=SubAgentStatus.CANCELLED,
            error="cancelled by test",
        )
        return True


def _make_tool_registry(subagent_registry=None):
    settings = get_settings()
    return AgentToolRegistry(
        settings=settings,
        retriever=Mock(),
        event_log=Mock(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        subagent_registry=subagent_registry,
        harness_factory=(lambda _config: Mock()) if subagent_registry is not None else None,
    )


def test_agents_list_command_shows_profiles(test_env):
    _ = test_env
    result = runner.invoke(app, ["agents", "list"])
    assert result.exit_code == 0
    assert "default (default)" in result.stdout
    assert "execution" in result.stdout
    assert "memory-curator" in result.stdout
    assert "repo-scanner" in result.stdout
    assert "research" in result.stdout
    assert "security-reviewer" in result.stdout


def test_tool_registry_lists_agent_profiles(test_env):
    _ = test_env
    tools = _make_tool_registry()
    result = tools.run("list_agent_profiles", {})
    assert "profiles" in result
    assert "default" in result["profiles"]
    assert "execution" in result["profiles"]
    assert "memory-curator" in result["profiles"]
    assert "repo-scanner" in result["profiles"]
    assert "research" in result["profiles"]
    assert "security-reviewer" in result["profiles"]
    assert "travel" in result["profiles"]


def test_execution_profile_defaults_match_registry(test_env):
    _ = test_env
    settings = get_settings()
    profile = settings.agents.profiles["execution"]

    assert (
        profile.description
        == "Local-first execution agent with explicit planning and approval gates"
    )
    assert profile.think_level == "high"
    assert profile.web_mode == "auto"
    assert profile.top_k == 8
    assert profile.max_steps == 12
    assert profile.timeout_s == 240
    assert profile.lane == "workflow"


def test_specialist_subagent_profiles_match_registry(test_env):
    _ = test_env
    settings = get_settings()

    repo_scanner = settings.agents.profiles["repo-scanner"]
    assert repo_scanner.web_mode == "off"
    assert repo_scanner.lane == "coder"
    assert repo_scanner.tool_sets == ["code", "git", "research", "testing"]

    security_reviewer = settings.agents.profiles["security-reviewer"]
    assert security_reviewer.think_level == "high"
    assert security_reviewer.top_k == 6
    assert security_reviewer.tool_sets == ["code", "git", "research", "testing"]

    memory_curator = settings.agents.profiles["memory-curator"]
    assert memory_curator.lane == "research"
    assert memory_curator.tool_sets == ["projects", "research"]


def test_spawn_subagent_applies_profile_defaults(test_env):
    _ = test_env
    registry = _DummySubAgentRegistry()
    tools = _make_tool_registry(subagent_registry=registry)
    settings = get_settings()

    profile = settings.agents.profiles["research"]
    result = tools.run(
        "spawn_subagent",
        {"name": "deep-research", "task": "compare options", "agent_type": "research"},
    )

    assert "error" not in result
    assert registry.last_config is not None
    assert registry.last_config.lane == profile.lane
    assert registry.last_config.max_steps == profile.max_steps
    assert registry.last_config.timeout_s == profile.timeout_s
    assert registry.last_config.top_k == profile.top_k
    assert registry.last_config.web_mode == profile.web_mode


def test_run_agent_team_merges_outputs(test_env):
    _ = test_env
    registry = _DummySubAgentRegistry()
    tools = _make_tool_registry(subagent_registry=registry)

    result = tools.run("run_agent_team", {"task": "Design and ship the next release"})

    assert result["status"] == "completed"
    assert set(result["team"].keys()) == {"planner", "research", "critic"}
    assert result["team"]["planner"]["status"] == "completed"
    assert result["team"]["research"]["status"] == "completed"
    assert result["team"]["critic"]["status"] == "completed"
    assert "Planner:" in result["merged_summary"]
    assert "Research:" in result["merged_summary"]
    assert "Critic:" in result["merged_summary"]
    assert [cfg.agent_type for cfg in registry.spawned_configs[:3]] == [
        "planner",
        "research",
        "critic",
    ]
    assert registry.spawned_configs[0].ownership_scope == ("team:planner",)
    assert registry.spawned_configs[0].work_definition["shared_context"] == [
        "Team objective: Design and ship the next release"
    ]
    assert registry.spawned_configs[2].delegation_pattern == "evaluator_optimizer"
    assert registry.spawned_configs[2].work_definition["deliverable"].startswith("Risks")


def test_run_agent_team_falls_back_when_specialized_profiles_missing(test_env):
    _ = test_env
    registry = _DummySubAgentRegistry()
    tools = _make_tool_registry(subagent_registry=registry)
    tools._agent_profiles = {"default": tools._agent_profiles["default"]}
    tools.settings.agents.default_profile = "default"

    result = tools.run("run_agent_team", {"task": "Plan a lightweight workflow"})

    assert result["status"] == "completed"
    assert [cfg.agent_type for cfg in registry.spawned_configs[:3]] == [
        "default",
        "default",
        "default",
    ]


def test_check_and_list_subagents_return_lifecycle_metadata(test_env):
    _ = test_env
    registry = _DummySubAgentRegistry()
    tools = _make_tool_registry(subagent_registry=registry)

    spawned = tools.run(
        "spawn_subagent",
        {"name": "deep-research", "task": "compare options", "agent_type": "research"},
    )
    agent_id = spawned["agent_id"]

    checked = tools.run("check_subagent", {"agent_id": agent_id})
    listed = tools.run("list_subagents", {"status": "completed"})

    assert checked["agent_id"] == agent_id
    assert checked["status"] == "completed"
    assert checked["config"]["agent_type"] == "research"
    assert checked["config"]["lane"] == registry.last_config.lane
    assert listed["count"] == 1
    assert listed["subagents"][0]["agent_id"] == agent_id
    assert listed["subagents"][0]["config"]["name"] == "deep-research"


def test_cancel_subagent_returns_updated_snapshot(test_env):
    _ = test_env
    registry = _DummySubAgentRegistry()
    tools = _make_tool_registry(subagent_registry=registry)

    spawned = tools.run(
        "spawn_subagent",
        {"name": "worker", "task": "draft plan", "agent_type": "default"},
    )
    agent_id = spawned["agent_id"]

    cancelled = tools.run("cancel_subagent", {"agent_id": agent_id})

    assert cancelled["cancelled"] is True
    assert cancelled["subagent"]["agent_id"] == agent_id
    assert cancelled["subagent"]["status"] == "cancelled"
    assert agent_id in registry.cancelled


def test_http_request_get_not_write_gated_in_ask_mode(test_env):
    _ = test_env
    tools = _make_tool_registry()
    tools.set_permission_mode(PermissionMode.ASK)

    result = tools.run("http_request", {"url": "http://example.invalid", "method": "GET"})
    assert "error" in result
    assert "Write confirmation required" not in str(result.get("error", ""))


def test_http_request_post_requires_confirmation_in_ask_mode(test_env):
    _ = test_env
    tools = _make_tool_registry()
    tools.set_permission_mode(PermissionMode.ASK)

    result = tools.run("http_request", {"url": "http://example.invalid", "method": "POST"})
    assert "error" in result
    assert "Write confirmation required" in result["error"]


def test_http_request_get_allowed_in_plan_mode_while_post_blocked(test_env):
    _ = test_env
    tools = _make_tool_registry()
    tools.set_permission_mode(PermissionMode.PLAN)

    get_result = tools.run("http_request", {"url": "http://example.invalid", "method": "GET"})
    assert "error" in get_result
    assert "Plan mode blocks write tool" not in str(get_result.get("error", ""))

    post_result = tools.run("http_request", {"url": "http://example.invalid", "method": "POST"})
    assert "error" in post_result
    assert "Plan mode blocks write tool" in post_result["error"]


def test_tool_registry_run_with_context_collects_citations_and_trace(test_env):
    _ = test_env
    tools = _make_tool_registry()
    tools.retriever.search.return_value = [
        SearchResult(
            content="Auth timeout decision",
            source_path="vault/decisions.md",
            anchor="vault/decisions.md#auth-timeout",
            heading="Auth Timeout",
            score=0.91,
            source_type="vector",
        )
    ]
    result = tools.run_with_context(
        "local_search",
        {"query": "auth timeout", "top_k": 1},
        run_context=RunContext(
            session_id="sess_1",
            trace_id="trace_1",
            permission_mode=PermissionMode.ASK.value,
            web_mode="off",
        ),
    )
    assert result.status == "ok"
    assert result.error is None
    assert result.citations
    assert result.citations[0].get("anchor") == "vault/decisions.md#auth-timeout"
    assert int(result.telemetry.get("latency_ms", -1)) >= 0
    assert result.telemetry.get("trace_id") == "trace_1"


def test_tool_registry_run_with_context_blocks_write_in_plan_mode(test_env):
    _ = test_env
    tools = _make_tool_registry()
    tools.set_permission_mode(PermissionMode.PLAN)
    result = tools.run_with_context(
        "ingest_path",
        {"path": "vault"},
        run_context=RunContext(
            session_id="sess_2",
            trace_id="trace_2",
            permission_mode=PermissionMode.PLAN.value,
            web_mode="off",
        ),
    )
    assert result.status == "error"
    assert "Plan mode blocks write tool" in str(result.error)
    assert "write" in result.risk_tags


def test_tool_registry_run_with_context_enforces_shared_delegated_tool_budget(test_env):
    _ = test_env
    tools = _make_tool_registry()
    tools.retriever.search.return_value = [
        SearchResult(
            content="Auth timeout decision",
            source_path="vault/decisions.md",
            anchor="vault/decisions.md#auth-timeout",
            heading="Auth Timeout",
            score=0.91,
            source_type="vector",
        )
    ]
    shared_budget = ToolCallBudget(max_tool_calls=1)
    run_context = RunContext(
        session_id="sess_budget_1",
        trace_id="trace_budget_1",
        permission_mode=PermissionMode.ASK.value,
        web_mode="off",
        metadata={"tool_budget": shared_budget},
    )

    first = tools.run_with_context(
        "local_search",
        {"query": "auth timeout", "top_k": 1},
        run_context=run_context,
    )
    second = tools.run_with_context(
        "local_search",
        {"query": "auth timeout", "top_k": 1},
        run_context=run_context,
    )

    assert first.status == "ok"
    assert second.status == "error"
    assert "budget exhausted" in str(second.error).lower()
    assert second.telemetry.get("error_code") == "budget_exceeded"
    assert shared_budget.tool_calls_used == 1


def test_spawn_subagent_inherits_and_exhausts_parent_delegation_budget(test_env):
    _ = test_env
    registry = _DummySubAgentRegistry()
    tools = _make_tool_registry(subagent_registry=registry)
    run_context = RunContext(
        session_id="sess_recursive_1",
        trace_id="trace_recursive_1",
        permission_mode=PermissionMode.ASK.value,
        web_mode="auto",
        metadata={
            "budget_scope": {
                "recursion_depth": 1,
                "max_recursion_depth": 3,
                "max_tool_calls": 2,
                "max_wall_time_sec": 9,
                "memory_write_scope": "proposal_only",
                "allow_external_side_effects": False,
            },
            "delegation_budget": DelegationBudget(max_tool_calls=2),
        },
    )

    first = tools.run_with_context(
        "spawn_subagent",
        {
            "name": "recursive-research",
            "task": "compare governed delegation strategies",
            "agent_type": "research",
        },
        run_context=run_context,
    )
    second = tools.run_with_context(
        "spawn_subagent",
        {
            "name": "recursive-research-2",
            "task": "compare governed delegation strategies again",
            "agent_type": "research",
        },
        run_context=run_context,
    )

    assert first.status == "running"
    assert second.status == "error"
    assert "delegation budget exhausted" in str(second.error).lower()
    assert len(registry.spawned_configs) == 1
    assert registry.last_config is not None
    assert registry.last_config.recursion_depth == 1
    assert registry.last_config.max_recursion_depth == 3
    assert registry.last_config.max_tool_calls == 2
    assert registry.last_config.max_wall_time_sec == 9
    assert registry.last_config.memory_write_scope == "proposal_only"
    assert registry.last_config.allow_external_side_effects is False


def test_spawn_subagent_rejects_exhausted_parent_wall_clock_budget(test_env):
    _ = test_env
    registry = _DummySubAgentRegistry()
    tools = _make_tool_registry(subagent_registry=registry)
    run_context = RunContext(
        session_id="sess_recursive_expired_time",
        trace_id="trace_recursive_expired_time",
        permission_mode=PermissionMode.ASK.value,
        web_mode="auto",
        metadata={
            "budget_scope": {
                "recursion_depth": 0,
                "max_recursion_depth": 3,
                "max_tool_calls": 2,
                "max_wall_time_sec": 9,
                "memory_write_scope": "proposal_only",
                "allow_external_side_effects": False,
            },
            "run_deadline_monotonic": time.monotonic() - 1.0,
            "delegation_budget": DelegationBudget(max_tool_calls=2),
        },
    )

    result = tools.run_with_context(
        "spawn_subagent",
        {
            "name": "expired-recursive-research",
            "task": "compare governed delegation strategies",
            "agent_type": "research",
        },
        run_context=run_context,
    )

    assert result.status == "error"
    assert "wall-clock budget exhausted" in str(result.error).lower()
    assert not registry.spawned_configs


def test_spawn_subagent_rejects_exhausted_parent_recursion_depth(test_env):
    _ = test_env
    registry = _DummySubAgentRegistry()
    tools = _make_tool_registry(subagent_registry=registry)
    run_context = RunContext(
        session_id="sess_recursive_depth_limit",
        trace_id="trace_recursive_depth_limit",
        permission_mode=PermissionMode.ASK.value,
        web_mode="auto",
        metadata={
            "budget_scope": {
                "recursion_depth": 2,
                "max_recursion_depth": 3,
                "max_tool_calls": 2,
                "max_wall_time_sec": 9,
                "memory_write_scope": "proposal_only",
                "allow_external_side_effects": False,
            },
            "run_deadline_monotonic": time.monotonic() + 30.0,
            "delegation_budget": DelegationBudget(max_tool_calls=2),
        },
    )

    result = tools.run_with_context(
        "spawn_subagent",
        {
            "name": "depth-limited-recursive-research",
            "task": "compare governed delegation strategies",
            "agent_type": "research",
        },
        run_context=run_context,
    )

    assert result.status == "error"
    assert "recursive delegation depth exhausted" in str(result.error).lower()
    assert not registry.spawned_configs


def test_memory_update_merge_action_merges_and_deprecates_other(test_env):
    _ = test_env
    settings = get_settings()
    settings.memory.enabled = True
    run_migrations(settings.paths.db_path)
    tools = _make_tool_registry()
    tools.set_permission_mode(PermissionMode.AUTO_EDIT)

    first = tools.run(
        "memory_store",
        {
            "content": "User prefers concise dashboards.",
            "category": "preference",
            "source_type": "user_stated",
            "confidence": 0.95,
        },
    )
    assert "error" not in first
    second = tools.run(
        "memory_store",
        {
            "content": "User prefers concise dashboard summaries.",
            "category": "preference",
            "source_type": "user_stated",
            "confidence": 0.95,
        },
    )
    assert "error" not in second
    first_id = str(first["memory"]["memory_id"])
    second_id = str(second["memory"]["memory_id"])

    merged = tools.run(
        "memory_update",
        {
            "memory_id": first_id,
            "action": "merge",
            "other_memory_id": second_id,
        },
    )
    assert "error" not in merged
    canonical_id = str(merged["memory"]["memory_id"])
    merged_from = str(merged["merged_from"])
    assert canonical_id in {first_id, second_id}
    assert merged_from in {first_id, second_id}
    assert canonical_id != merged_from

    store = tools._memory_store
    assert store is not None
    superseded = store.ltm_get(merged_from)
    assert superseded is not None
    assert superseded.status == "deprecated"
