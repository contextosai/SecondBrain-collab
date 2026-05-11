"""SDK agent discovery facade tests."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

import pytest

from brain.agent_builder._catalog_tools import READ_ONLY_TOOL_POLICIES
from brain.agent_builder.catalog import CAPABILITY_CATALOG_TAG, iter_builtin_agent_definitions
from brain.agent_builder.models import AgentManifest, CapabilitiesSpec, ToolsSpec
from brain.agent_builder.registry import AgentRegistry
from brain.agent_builder.runtime import CallResult, ExecutionResult
from brain.agent_builder.seed import seed_builtin_agents
from brain.config import get_settings
from brain.sdk import (
    AgentDiscoveryClient,
    AgentListFilters,
    AgentRunPolicy,
    AgentRunRequest,
    AgentRunResult,
    SDKAgentPromptPack,
    SDKAgentSummary,
    SDKBuiltinAgentDefinition,
    SDKBuiltinAgentPrompt,
    SDKBuiltinCatalogRegistryStatus,
    SecondBrain,
)

pytestmark = [pytest.mark.slow]


class _FakeHTTPResponse:
    def __init__(self, payload: dict):
        self._body = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self) -> bytes:
        return self._body


def _seed_catalog() -> object:
    settings = get_settings()
    seeded = seed_builtin_agents(settings, force=True)
    assert seeded >= 30
    return settings


def test_agent_discovery_client_lists_catalog_agents_locally(test_env) -> None:
    _ = test_env
    settings = _seed_catalog()
    client = AgentDiscoveryClient.local(
        db_path=settings.paths.db_path,
        state_dir=settings.paths.state_dir,
    )

    agents = client.list(tags=[CAPABILITY_CATALOG_TAG])

    assert len(agents) == 30
    assert all(isinstance(agent, SDKAgentSummary) for agent in agents)
    assert {agent.slug for agent in agents if "healthcare" in agent.capabilities["domains"]} == {
        "healthcare-intelligence"
    }

    planning = client.get("planning")
    assert planning is not None
    assert planning.entrypoint == "template_runtime"
    assert planning.capabilities["patterns"] == ["plan-execute"]

    prompts = client.prompts("PlanningAgent")
    assert isinstance(prompts, SDKAgentPromptPack)
    assert prompts.files["system"] == "prompts/system.md"
    assert "PlanningAgent" in (prompts.system or "")


def test_agent_discovery_client_exposes_builtin_catalog_without_seeding(test_env) -> None:
    _ = test_env
    settings = get_settings()
    client = AgentDiscoveryClient.local(
        db_path=settings.paths.db_path,
        state_dir=settings.paths.state_dir,
    )

    definitions = client.builtin_catalog()

    assert len(definitions) == 30
    assert all(isinstance(definition, SDKBuiltinAgentDefinition) for definition in definitions)
    assert [definition.ordinal for definition in definitions] == list(range(1, 31))
    assert all(definition.safety_profile == "advisory_read_only" for definition in definitions)
    assert all(definition.tool_allowlist for definition in definitions)

    healthcare = client.builtin_catalog(domains=["healthcare"])
    assert [definition.slug for definition in healthcare] == ["healthcare-intelligence"]

    perception = client.builtin_catalog(patterns=["perception"])
    assert [definition.slug for definition in perception] == ["embodied-intelligence"]

    planning = client.builtin_definition("planning")
    assert planning is not None
    assert planning.agent_id == "agent-builtin-catalog-planning"
    assert planning.prompt_id == "agents.catalog.planning"
    assert planning.runtime["max_turns"] == 8

    prompt = client.builtin_prompt("planning")
    assert isinstance(prompt, SDKBuiltinAgentPrompt)
    assert prompt.prompt_id == "agents.catalog.planning"
    assert prompt.agent_name == "PlanningAgent"
    assert prompt.messages[0]["role"] == "system"
    assert "PlanningAgent" in prompt.system
    assert "Instructions" in prompt.instructions

    status = client.builtin_catalog_status()
    assert isinstance(status, SDKBuiltinCatalogRegistryStatus)
    assert status.total == 30
    assert status.registered_count == 0
    assert status.prompt_pack_count == 0
    assert "planning" in status.missing_slugs


def test_secondbrain_exposes_agent_discovery_helpers(test_env) -> None:
    _ = test_env
    settings = _seed_catalog()
    sb = SecondBrain.local(
        vault_path=settings.paths.vault,
        state_dir=settings.paths.state_dir,
        db_path=settings.paths.db_path,
        chroma_dir=settings.paths.chroma_dir,
    )

    filtered = sb.list_agents(
        filters=AgentListFilters(
            tags=[CAPABILITY_CATALOG_TAG],
            domains=["healthcare"],
        )
    )

    assert [agent.slug for agent in filtered] == ["healthcare-intelligence"]
    assert sb.get_agent("planning").name == "PlanningAgent"
    assert sb.agent_prompts("planning").pack_id == "prompts.planning"
    assert len(sb.builtin_agent_catalog()) == 30
    assert sb.builtin_agent_definition("planning").name == "PlanningAgent"
    assert "PlanningAgent" in sb.builtin_agent_prompt("planning").system
    catalog_status = sb.builtin_agent_catalog_status()
    assert catalog_status.registered_count == 30
    assert catalog_status.prompt_pack_count == 30


def test_agent_run_policy_explains_default_sdk_eligibility(test_env) -> None:
    _ = test_env
    settings = _seed_catalog()
    registry = AgentRegistry.from_settings(settings)
    registry.register_agent(
        AgentManifest(
            name="UnsafeWriterAgent",
            capabilities=CapabilitiesSpec(intents=["unsafe_writer_test"]),
            tools=ToolsSpec(tool_allowlist=["local_search", "write_file"]),
        )
    )
    client = AgentDiscoveryClient.local(
        db_path=settings.paths.db_path,
        state_dir=settings.paths.state_dir,
    )

    planning = client.run_policy("planning")
    assert isinstance(planning, AgentRunPolicy)
    assert planning.default_sdk_runnable is True
    assert planning.advisory_read_only is True
    assert planning.blocked_tools == []
    assert planning.reasons == []

    unsafe = client.run_policy("UnsafeWriterAgent")
    assert unsafe.default_sdk_runnable is False
    assert unsafe.advisory_read_only is False
    assert unsafe.blocked_tools == ["write_file"]
    assert "agent is not tagged/profiled as advisory-read-only" in unsafe.reasons
    assert "agent declares write-capable or external-action tools" in unsafe.reasons

    blocked = client.run("UnsafeWriterAgent", "try to write")
    assert blocked.status == "error"
    assert "write-capable" in (blocked.error or "")


def test_agent_discovery_client_runs_advisory_agent_locally(test_env, monkeypatch) -> None:
    _ = test_env
    settings = _seed_catalog()
    seen: dict[str, object] = {}

    def fake_call_agent(
        self,  # noqa: ANN001
        to_agent_id: str,
        intent: str,
        payload: dict,
        **kwargs,
    ) -> CallResult:
        seen.update(
            {
                "to_agent_id": to_agent_id,
                "intent": intent,
                "payload": payload,
                "kwargs": kwargs,
            }
        )
        return CallResult(
            message_id="sdk-msg",
            trace_id="sdk-trace",
            to_agent_id=to_agent_id,
            intent=intent,
            status="completed",
            execution=ExecutionResult(
                message_id="sdk-msg",
                task_id="task_sdk-msg",
                context_id="ctx_sdk-msg",
                to_agent_id=to_agent_id,
                intent=intent,
                status="completed",
                result={
                    "text": f"plan: {payload['query']}",
                    "terminal_reason": "stop",
                    "local_citations": [],
                    "web_citations": [],
                    "rendered_content_paths": [],
                },
            ),
        )

    monkeypatch.setattr("brain.agent_builder.runtime.AgentRuntime.call_agent", fake_call_agent)
    client = AgentDiscoveryClient.local(
        db_path=settings.paths.db_path,
        state_dir=settings.paths.state_dir,
    )

    result = client.run("planning", AgentRunRequest(query="Break down the SDK rollout."))

    assert isinstance(result, AgentRunResult)
    assert result.status == "completed"
    assert result.agent_slug == "planning"
    assert result.text == "plan: Break down the SDK rollout."
    assert result.message_id == "sdk-msg"
    assert seen["to_agent_id"] == "agent-builtin-catalog-planning"
    assert seen["intent"] == "planning_decompose_goal"
    assert seen["payload"] == {
        "query": "Break down the SDK rollout.",
        "question": "Break down the SDK rollout.",
    }
    assert seen["kwargs"] == {"conversation_id": None, "execute_local": True}


def test_agent_discovery_client_runs_representative_agent_for_each_tool_policy_alias(
    test_env,
    monkeypatch,
) -> None:
    _ = test_env
    settings = _seed_catalog()
    seen: list[dict[str, object]] = []

    representative_by_alias = {
        alias: next(
            definition
            for definition in iter_builtin_agent_definitions()
            if alias in definition.tool_policies
        )
        for alias in READ_ONLY_TOOL_POLICIES
    }

    def fake_call_agent(
        self,  # noqa: ANN001
        to_agent_id: str,
        intent: str,
        payload: dict,
        **kwargs,
    ) -> CallResult:
        seen.append(
            {
                "to_agent_id": to_agent_id,
                "intent": intent,
                "payload": payload,
                "kwargs": kwargs,
            }
        )
        return CallResult(
            message_id=f"sdk-msg-{len(seen)}",
            trace_id=f"sdk-trace-{len(seen)}",
            to_agent_id=to_agent_id,
            intent=intent,
            status="completed",
            execution=ExecutionResult(
                message_id=f"sdk-msg-{len(seen)}",
                task_id=f"task_sdk-msg-{len(seen)}",
                context_id=f"ctx_sdk-msg-{len(seen)}",
                to_agent_id=to_agent_id,
                intent=intent,
                status="completed",
                result={
                    "text": f"{to_agent_id}: {payload['query']}",
                    "terminal_reason": "stop",
                    "local_citations": [],
                    "web_citations": [],
                    "rendered_content_paths": [],
                },
            ),
        )

    monkeypatch.setattr("brain.agent_builder.runtime.AgentRuntime.call_agent", fake_call_agent)
    client = AgentDiscoveryClient.local(
        db_path=settings.paths.db_path,
        state_dir=settings.paths.state_dir,
    )

    for alias, definition in representative_by_alias.items():
        policy = client.run_policy(definition.slug)
        assert policy.default_sdk_runnable is True, (alias, policy.reasons)
        assert policy.advisory_read_only is True
        assert policy.blocked_tools == []
        assert set(READ_ONLY_TOOL_POLICIES[alias]).issubset(policy.tool_allowlist)

        result = client.run(definition.slug, f"Smoke {alias}")

        assert result.status == "completed"
        assert result.agent_id == definition.agent_id
        assert result.agent_slug == definition.slug
        assert result.intent == definition.intents[0]
        assert result.text == f"{definition.agent_id}: Smoke {alias}"

    assert len(seen) == len(READ_ONLY_TOOL_POLICIES)
    assert {call["to_agent_id"] for call in seen} == {
        definition.agent_id for definition in representative_by_alias.values()
    }
    assert all(call["kwargs"] == {"conversation_id": None, "execute_local": True} for call in seen)


def test_secondbrain_run_agent_helper_uses_agent_sdk(test_env, monkeypatch) -> None:
    _ = test_env
    settings = _seed_catalog()

    monkeypatch.setattr(
        "brain.agent_builder.runtime.AgentRuntime.call_agent",
        lambda self, to_agent_id, intent, payload, **kwargs: CallResult(
            message_id="sdk-msg",
            trace_id="sdk-trace",
            to_agent_id=to_agent_id,
            intent=intent,
            status="completed",
            execution=ExecutionResult(
                message_id="sdk-msg",
                task_id="task_sdk-msg",
                context_id="ctx_sdk-msg",
                to_agent_id=to_agent_id,
                intent=intent,
                status="completed",
                result={"text": payload["query"]},
            ),
        ),
    )
    sb = SecondBrain.local(
        vault_path=settings.paths.vault,
        state_dir=settings.paths.state_dir,
        db_path=settings.paths.db_path,
        chroma_dir=settings.paths.chroma_dir,
    )

    assert sb.run_agent("planning", "Draft a plan").text == "Draft a plan"


def test_agent_discovery_client_http_mode_uses_sdk_routes(monkeypatch) -> None:
    calls: list[tuple[str, str, dict[str, list[str]]]] = []
    agent_payload = {
        "id": "agent-builtin-catalog-healthcare-intelligence",
        "slug": "healthcare-intelligence",
        "name": "HealthcareIntelligenceAgent",
        "version": "0.1.0",
        "entrypoint": "template_runtime",
        "capabilities": {
            "tags": [CAPABILITY_CATALOG_TAG],
            "domains": ["healthcare", "research"],
            "patterns": ["rag", "reflexion"],
            "modalities": ["text"],
            "safety_profile": "advisory_read_only",
        },
        "tools": {"tool_allowlist": ["local_search"]},
    }
    builtin_payload = {
        "ordinal": 2,
        "agent_id": "agent-builtin-catalog-planning",
        "slug": "planning",
        "name": "PlanningAgent",
        "description": "Plans work",
        "prompt_id": "agents.catalog.planning",
        "intents": ["planning_decompose_goal"],
        "domains": ["planning"],
        "patterns": ["plan-execute"],
        "modalities": ["text"],
        "safety_profile": "advisory_read_only",
        "tool_policies": ["core"],
        "tool_allowlist": ["local_search"],
        "safety_notes": [],
        "eval_smoke": [],
        "memory_needs": [],
        "runtime": {"max_turns": 8, "timeout_s": 180, "token_budget": 2000},
    }
    builtin_prompt_payload = {
        "agent_id": "agent-builtin-catalog-planning",
        "agent_slug": "planning",
        "agent_name": "PlanningAgent",
        "prompt_id": "agents.catalog.planning",
        "version": "1.0.0",
        "kind": "messages",
        "status": "active",
        "source": "builtin",
        "description": "Advisory planning agent",
        "tags": ["agents", "builtin", "capability-catalog", "production"],
        "messages": [
            {"role": "system", "content": "PlanningAgent system"},
            {"role": "developer", "content": "Instructions"},
        ],
        "system": "PlanningAgent system",
        "instructions": "Instructions",
    }
    builtin_status_payload = {
        "total": 30,
        "registered_count": 30,
        "prompt_pack_count": 30,
        "runnable_count": 30,
        "missing_slugs": [],
        "prompt_pack_missing_slugs": [],
        "entries": [
            {
                "ordinal": 2,
                "agent_id": "agent-builtin-catalog-planning",
                "slug": "planning",
                "name": "PlanningAgent",
                "registered": True,
                "prompt_pack_registered": True,
                "default_sdk_runnable": True,
                "definition_prompt_id": "agents.catalog.planning",
                "manifest_version": "0.1.0",
                "manifest_prompt_pack_id": "prompts.planning",
                "prompt_pack_id": "prompts.planning",
                "prompt_pack_version": "0.1.0",
                "issues": [],
            }
        ],
    }
    prompt_payload = {
        "pack_id": "prompts.healthcare-intelligence",
        "agent_id": "agent-builtin-catalog-healthcare-intelligence",
        "version": "0.1.0",
        "files": {"system": "prompts/system.md", "instructions": "prompts/instructions.md"},
        "system": "HealthcareIntelligenceAgent system",
        "instructions": "Read-only instructions",
    }
    policy_payload = {
        "agent_id": "agent-builtin-catalog-healthcare-intelligence",
        "agent_slug": "healthcare-intelligence",
        "agent_name": "HealthcareIntelligenceAgent",
        "exists": True,
        "default_sdk_runnable": True,
        "advisory_read_only": True,
        "local_executable": True,
        "entrypoint": "template_runtime",
        "safety_profile": "advisory_read_only",
        "tags": [CAPABILITY_CATALOG_TAG, "advisory-read-only"],
        "tool_allowlist": ["local_search"],
        "blocked_tools": [],
        "reasons": [],
    }
    run_payload = {
        "agent_id": "agent-builtin-catalog-healthcare-intelligence",
        "agent_slug": "healthcare-intelligence",
        "agent_name": "HealthcareIntelligenceAgent",
        "intent": "healthcare_intelligence_summary",
        "status": "completed",
        "text": "summary",
        "message_id": "sdk-msg",
        "trace_id": "sdk-trace",
    }

    def fake_urlopen(request, timeout):  # noqa: ANN001
        parsed = urlparse(request.full_url)
        calls.append((request.get_method(), parsed.path, parse_qs(parsed.query)))
        if parsed.path == "/sdk/agents":
            assert parse_qs(parsed.query) == {
                "tag": [CAPABILITY_CATALOG_TAG],
                "domain": ["healthcare"],
            }
            return _FakeHTTPResponse({"agents": [agent_payload]})
        if parsed.path == "/sdk/agents/builtin-catalog":
            assert parse_qs(parsed.query) == {"domain": ["planning"]}
            return _FakeHTTPResponse({"definitions": [builtin_payload]})
        if parsed.path == "/sdk/agents/builtin-catalog/status":
            return _FakeHTTPResponse(builtin_status_payload)
        if parsed.path == "/sdk/agents/builtin-catalog/planning":
            return _FakeHTTPResponse(builtin_payload)
        if parsed.path == "/sdk/agents/builtin-catalog/planning/prompt":
            return _FakeHTTPResponse(builtin_prompt_payload)
        if parsed.path == "/sdk/agents/healthcare-intelligence":
            return _FakeHTTPResponse(agent_payload)
        if parsed.path == "/sdk/agents/healthcare-intelligence/prompts":
            return _FakeHTTPResponse(prompt_payload)
        if parsed.path == "/sdk/agents/healthcare-intelligence/run-policy":
            return _FakeHTTPResponse(policy_payload)
        if parsed.path == "/sdk/agents/healthcare-intelligence/run":
            assert json.loads(request.data.decode("utf-8"))["query"] == "Summarize this."
            return _FakeHTTPResponse(run_payload)
        raise AssertionError(request.full_url)

    monkeypatch.setattr("brain.sdk.agents.urlopen", fake_urlopen)

    client = AgentDiscoveryClient.connect("http://localhost:8765", auth_token="token")

    agents = client.list(tags=[CAPABILITY_CATALOG_TAG], domains=["healthcare"])
    assert [agent.slug for agent in agents] == ["healthcare-intelligence"]
    assert [item.slug for item in client.builtin_catalog(domains=["planning"])] == ["planning"]
    assert client.builtin_catalog_status().registered_count == 30
    assert client.builtin_definition("planning").agent_id == "agent-builtin-catalog-planning"
    assert client.builtin_prompt("planning").system == "PlanningAgent system"
    assert client.get("healthcare-intelligence").name == "HealthcareIntelligenceAgent"
    assert client.prompts("healthcare-intelligence").system == "HealthcareIntelligenceAgent system"
    assert client.run_policy("healthcare-intelligence").default_sdk_runnable is True
    assert client.run("healthcare-intelligence", "Summarize this.").text == "summary"
    assert calls == [
        (
            "GET",
            "/sdk/agents",
            {"tag": [CAPABILITY_CATALOG_TAG], "domain": ["healthcare"]},
        ),
        ("GET", "/sdk/agents/builtin-catalog", {"domain": ["planning"]}),
        ("GET", "/sdk/agents/builtin-catalog/status", {}),
        ("GET", "/sdk/agents/builtin-catalog/planning", {}),
        ("GET", "/sdk/agents/builtin-catalog/planning/prompt", {}),
        ("GET", "/sdk/agents/healthcare-intelligence", {}),
        ("GET", "/sdk/agents/healthcare-intelligence/prompts", {}),
        ("GET", "/sdk/agents/healthcare-intelligence/run-policy", {}),
        ("POST", "/sdk/agents/healthcare-intelligence/run", {}),
    ]
