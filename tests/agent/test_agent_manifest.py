"""Unit tests for AgentManifest + PromptPackManifest models."""

from __future__ import annotations

import pytest

from brain.agent_identity import LocalIdentityIssuer, Scope, user_principal
from brain.agent_builder.models import (
    A2AEnvelope,
    AgentLifecycle,
    AgentManifest,
    AgentRef,
    AgentOwnerKind,
    CapabilitiesSpec,
    EvalSpec,
    IOContract,
    MCPServerRef,
    MemorySpec,
    OwnershipSpec,
    PromptPackManifest,
    SubagentsSpec,
    ToolsSpec,
    _slug,
)

# ---------------------------------------------------------------------------
# _slug helper
# ---------------------------------------------------------------------------


def test_slug_basic():
    assert _slug("HelloWorldAgent") == "helloworldagent"


def test_slug_spaces():
    assert _slug("Hello World Agent") == "hello-world-agent"


def test_slug_special_chars():
    assert _slug("My Agent (v2)!") == "my-agent-v2"


def test_slug_empty_fallback():
    assert _slug("!@#") == "agent"


# ---------------------------------------------------------------------------
# AgentManifest construction + auto-slug
# ---------------------------------------------------------------------------


def test_manifest_auto_slug():
    m = AgentManifest(name="HelloWorldAgent")
    assert m.slug == "helloworldagent"


def test_manifest_exposes_canonical_agent_urn():
    m = AgentManifest(name="Hello World Agent", version="1.2.3")
    assert m.agent_urn == "agent:secondbrain/hello-world-agent@1.2.3"
    assert m.model_dump(mode="json")["agent_urn"] == m.agent_urn


def test_manifest_auto_pack_id():
    m = AgentManifest(name="MyAgent")
    assert m.prompts.pack_id == f"prompts.{m.slug}"


def test_manifest_explicit_slug():
    m = AgentManifest(name="My Agent", slug="my-custom-slug")
    assert m.slug == "my-custom-slug"


def test_manifest_required_fields():
    with pytest.raises(Exception):
        AgentManifest()  # name is required


def test_manifest_defaults():
    m = AgentManifest(name="TestAgent")
    assert m.version == "0.1.0"
    assert m.entrypoint == "template_runtime"
    assert m.runtime.max_turns == 10
    assert m.runtime.timeout_s == 300
    assert m.capabilities.intents == []
    assert m.capabilities.tags == []
    assert m.tools.mcp_servers == []
    assert m.subagents.children == []
    assert m.memory.needs == []
    assert m.ownership is None
    assert m.identity_scopes == []
    assert m.lifecycle == AgentLifecycle.ACTIVE
    assert not m.revoked


def test_manifest_with_capabilities():
    m = AgentManifest(
        name="InventoryAgent",
        description="Checks inventory levels",
        capabilities=CapabilitiesSpec(
            intents=["check_stock", "reorder"],
            tags=["inventory", "ops"],
            io_contract=IOContract(
                inputs={"sku": "product SKU"},
                outputs={"stock": "current count"},
            ),
        ),
    )
    assert "check_stock" in m.capabilities.intents
    assert "inventory" in m.capabilities.tags
    assert m.capabilities.io_contract.inputs["sku"] == "product SKU"


def test_manifest_with_mcp():
    m = AgentManifest(
        name="MCPAgent",
        tools=ToolsSpec(
            mcp_servers=[
                MCPServerRef(server_name="flights", tools=["search_flights"]),
                MCPServerRef(server_name="hotels"),
            ]
        ),
    )
    assert len(m.tools.mcp_servers) == 2
    assert m.tools.mcp_servers[0].server_name == "flights"
    assert m.tools.mcp_servers[1].tools == []


def test_manifest_with_subagents():
    m = AgentManifest(
        name="OrchestratorAgent",
        subagents=SubagentsSpec(
            children=[
                AgentRef(
                    agent_id="policy-checker",
                    role="Validates policy",
                    when_to_call="Before any write operation",
                )
            ]
        ),
    )
    assert len(m.subagents.children) == 1
    assert m.subagents.children[0].agent_id == "policy-checker"


def test_manifest_with_memory():
    m = AgentManifest(
        name="MemoryAgent",
        memory=MemorySpec(
            needs=["short_term", "episodic"],
            namespace="inventory",
            retention_days=30,
        ),
    )
    assert "short_term" in m.memory.needs
    assert m.memory.retention_days == 30


def test_manifest_with_eval():
    m = AgentManifest(
        name="TestedAgent",
        eval=EvalSpec(
            golden_tests=["check SKU-001 → 150 units"],
            smoke=["agent responds to greeting"],
        ),
    )
    assert len(m.eval.golden_tests) == 1
    assert len(m.eval.smoke) == 1


def test_manifest_with_ownership_and_identity_scopes():
    m = AgentManifest(
        name="OwnedAgent",
        ownership=OwnershipSpec(
            owner_id="team-platform",
            owner_kind=AgentOwnerKind.TEAM,
            tenant_id="tenant-a",
            signing_key_id="kid_123",
            created_by="user-123",
        ),
        identity_scopes=["tools:read", "memory:read", "tools:read"],
    )

    assert m.ownership is not None
    assert m.ownership.owner_id == "team-platform"
    assert m.ownership.owner_kind == AgentOwnerKind.TEAM
    assert m.ownership.lifecycle == AgentLifecycle.ACTIVE
    assert m.identity_scopes == ["memory:read", "tools:read"]
    assert not m.revoked


def test_manifest_revoked_lifecycle_property():
    m = AgentManifest(
        name="RevokedAgent",
        ownership=OwnershipSpec(
            owner_id="security",
            lifecycle=AgentLifecycle.REVOKED,
        ),
    )

    assert m.lifecycle == AgentLifecycle.REVOKED
    assert m.revoked


def test_manifest_ownership_requires_owner_id():
    with pytest.raises(Exception):
        OwnershipSpec(owner_id="")


# ---------------------------------------------------------------------------
# Serialisation round-trip
# ---------------------------------------------------------------------------


def test_manifest_json_roundtrip():
    m = AgentManifest(
        name="RoundtripAgent",
        description="Test serialisation",
        capabilities=CapabilitiesSpec(intents=["do_thing"], tags=["test"]),
        tools=ToolsSpec(mcp_servers=[MCPServerRef(server_name="test-mcp")]),
    )
    json_str = m.model_dump_json()
    m2 = AgentManifest.model_validate_json(json_str)
    assert m2.id == m.id
    assert m2.slug == m.slug
    assert m2.capabilities.intents == ["do_thing"]
    assert m2.tools.mcp_servers[0].server_name == "test-mcp"


def test_manifest_dict_roundtrip():
    m = AgentManifest(name="DictAgent")
    data = m.model_dump(mode="json")
    m2 = AgentManifest.model_validate(data)
    assert m2.id == m.id


# ---------------------------------------------------------------------------
# PromptPackManifest
# ---------------------------------------------------------------------------


def test_prompt_pack_manifest():
    pack = PromptPackManifest(
        pack_id="prompts.test",
        agent_id="agent-abc123",
        version="0.1.0",
        system_path="prompts/system.md",
        instructions_path="prompts/instructions.md",
    )
    assert pack.pack_id == "prompts.test"
    assert pack.system_path == "prompts/system.md"
    assert pack.examples_path is None


def test_prompt_pack_json_roundtrip():
    pack = PromptPackManifest(
        pack_id="prompts.rt",
        agent_id="agent-xyz",
        checksums={"system": "abc123"},
    )
    pack2 = PromptPackManifest.model_validate_json(pack.model_dump_json())
    assert pack2.pack_id == pack.pack_id
    assert pack2.checksums["system"] == "abc123"


# ---------------------------------------------------------------------------
# A2AEnvelope
# ---------------------------------------------------------------------------


def test_a2a_envelope_defaults():
    env = A2AEnvelope(from_agent_id="agent-a", to_agent_id="agent-b")
    assert env.kind == "task"
    assert env.intent == ""
    assert env.payload == {}
    assert env.on_behalf_of == []
    assert env.identity_claim == {}
    assert env.message_id.startswith("env_")
    assert env.trace_id.startswith("tr_")


def test_a2a_envelope_with_intent():
    env = A2AEnvelope(
        from_agent_id="orchestrator",
        to_agent_id="policy-checker",
        intent="validate_policy",
        payload={"request": "approve_order"},
    )
    assert env.intent == "validate_policy"
    assert env.payload["request"] == "approve_order"


def test_a2a_envelope_carries_principal_chain_and_identity_claim():
    issuer = LocalIdentityIssuer.from_secret("test-secret", key_id="test-key")
    principal = user_principal("user-123", tenant_id="tenant-a")
    claim = issuer.mint(
        subject="agent:secondbrain/orchestrator@0.1.0",
        run_id="run_a2a",
        principal_chain=[principal],
        scopes=[Scope.AGENT_SPAWN, Scope.TOOLS_READ],
    )

    env = A2AEnvelope(
        from_agent_id="orchestrator",
        to_agent_id="policy-checker",
        on_behalf_of=[principal],
        identity_claim=claim,
    )
    data = env.model_dump(mode="json")

    assert data["on_behalf_of"] == [
        {
            "kind": "user",
            "id": "user-123",
            "tenant_id": "tenant-a",
            "display": "",
        }
    ]
    assert data["identity_claim"]["sub"] == "agent:secondbrain/orchestrator@0.1.0"
    assert data["identity_claim"]["claim_hash"] == claim.claim_hash
