"""Tests for cached MCP alias registration in the agent tool registry."""

from __future__ import annotations

from unittest.mock import Mock, patch

from brain.agent.tools import AgentToolRegistry
from brain.mcp.cache import set_discovery
from brain.mcp.governance import MCPGovernanceStore
from brain.mcp.models import (
    AuthMeta,
    CanonicalCapability,
    CapabilityKind,
    CapabilityQualityScore,
    CapabilityUsageStats,
    CostMeta,
    DiscoveryResult,
    SafetyMeta,
    ServerReputationScore,
)

from tests.mcp.helpers import migrated_settings, settings


def _make_registry(enabled_tool_sets: list[str]) -> AgentToolRegistry:
    configured = settings()
    return AgentToolRegistry(
        settings=configured,
        retriever=Mock(),
        event_log=Mock(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        enabled_tool_sets=enabled_tool_sets,
    )


def _tool_capability(
    server_id: str, name: str, *, read_only: bool, description: str
) -> CanonicalCapability:
    return CanonicalCapability(
        provider=server_id,
        server_id=server_id,
        name=name,
        kind=CapabilityKind.TOOL,
        title=name.replace("_", " ").title(),
        description=description,
        input_schema={"type": "object", "properties": {"query": {"type": "string"}}},
        safety=SafetyMeta(read_only=read_only, requires_confirmation=not read_only),
        auth=AuthMeta(),
        cost=CostMeta(),
    )


def _quality_score(
    server_id: str, capability_name: str, composite_score: float
) -> CapabilityQualityScore:
    return CapabilityQualityScore(
        qualified_name=f"{server_id}:{capability_name}",
        server_id=server_id,
        capability_name=capability_name,
        reliability_score=composite_score,
        usefulness_score=composite_score,
        safety_score=95.0,
        friction_score=90.0,
        efficiency_score=90.0,
        composite_score=composite_score,
        explanation=("seeded",),
        stats=CapabilityUsageStats(
            qualified_name=f"{server_id}:{capability_name}",
            server_id=server_id,
            capability_name=capability_name,
            invocation_count=4,
            success_count=4,
            exposure_count=4,
        ),
    )


def test_registry_does_not_trigger_discovery_when_no_cached_mcp_aliases(test_env):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_servers = [
        {
            "name": "demo",
            "protocol": "mcp",
            "protocol_version": configured.control_plane.mcp_protocol_version,
            "transport": "stdio",
            "command": "demo",
            "enabled": True,
        }
    ]

    with patch(
        "brain.mcp.client.MCPClient.list_tools", side_effect=AssertionError("no discovery expected")
    ):
        registry = _make_registry(["mcp"])

    assert not any(name.startswith("mcp_demo_") for name in registry.tools)


def test_registry_registers_cached_read_only_mcp_aliases_for_pinned_and_high_scoring_tools(
    test_env,
):
    _ = test_env
    configured = migrated_settings()
    configured.control_plane.mcp_servers = [
        {
            "name": "demo",
            "protocol": "mcp",
            "protocol_version": configured.control_plane.mcp_protocol_version,
            "transport": "stdio",
            "command": "demo",
            "enabled": True,
        }
    ]

    search_notes = _tool_capability(
        "demo", "search_notes", read_only=True, description="Search notes."
    )
    get_note = _tool_capability("demo", "get_note", read_only=True, description="Fetch one note.")
    delete_note = _tool_capability(
        "demo", "delete_note", read_only=False, description="Delete a note."
    )
    set_discovery(
        f"demo:{configured.control_plane.mcp_protocol_version}",
        DiscoveryResult(
            server_id="demo",
            capabilities=(search_notes, get_note, delete_note),
            errors=(),
        ),
    )
    MCPGovernanceStore(configured.paths.db_path).set_override(
        target_type="capability",
        target_id="demo:get_note",
        action="pin",
        rationale="high leverage",
    )

    with (
        patch(
            "brain.agent.toolsets.mcp.MCPService.capability_scores",
            return_value=[
                _quality_score("demo", "search_notes", 82.0),
                _quality_score("demo", "delete_note", 96.0),
            ],
        ),
        patch(
            "brain.agent.toolsets.mcp.MCPService.server_scores",
            return_value=[
                ServerReputationScore(
                    server_id="demo",
                    reputation_score=88.0,
                    state="healthy",
                    reliability_score=90.0,
                    safety_score=90.0,
                    operator_burden_score=85.0,
                    explanation=("stable",),
                    capability_count=3,
                )
            ],
        ),
    ):
        registry = _make_registry(["mcp"])

    assert "mcp_demo_search_notes" in registry.tools
    assert "mcp_demo_get_note" in registry.tools
    assert "mcp_demo_delete_note" not in registry.tools
    alias_capability = registry.tools["mcp_demo_search_notes"].metadata["capability"]
    assert alias_capability["capability_class"] == "observe"
    assert alias_capability["transport"] == "mcp"
    assert alias_capability["read_only"] is True

    with patch(
        "brain.agent.toolsets.mcp.MCPService.call_tool",
        return_value={
            "success": True,
            "output": {"items": [{"id": "n1"}]},
            "policy_decision": {"requires_confirmation": False},
        },
    ) as mock_call:
        result = registry.run("mcp_demo_search_notes", {"query": "incident"})

    assert result["items"] == [{"id": "n1"}]
    assert mock_call.call_args.kwargs == {
        "server_id": "demo",
        "capability_name": "search_notes",
        "arguments": {"query": "incident"},
    }


def test_registry_skips_aliases_for_quarantined_servers(test_env):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_servers = [
        {
            "name": "demo",
            "protocol": "mcp",
            "protocol_version": configured.control_plane.mcp_protocol_version,
            "transport": "stdio",
            "command": "demo",
            "enabled": True,
        }
    ]
    set_discovery(
        f"demo:{configured.control_plane.mcp_protocol_version}",
        DiscoveryResult(
            server_id="demo",
            capabilities=(
                _tool_capability(
                    "demo", "search_notes", read_only=True, description="Search notes."
                ),
            ),
            errors=(),
        ),
    )

    with (
        patch(
            "brain.agent.toolsets.mcp.MCPService.capability_scores",
            return_value=[_quality_score("demo", "search_notes", 84.0)],
        ),
        patch(
            "brain.agent.toolsets.mcp.MCPService.server_scores",
            return_value=[
                ServerReputationScore(
                    server_id="demo",
                    reputation_score=12.0,
                    state="quarantined",
                    reliability_score=10.0,
                    safety_score=50.0,
                    operator_burden_score=20.0,
                    explanation=("manual_quarantine",),
                    capability_count=1,
                )
            ],
        ),
    ):
        registry = _make_registry(["mcp"])

    assert "mcp_demo_search_notes" not in registry.tools
