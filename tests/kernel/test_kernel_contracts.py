"""Tests for brain.kernel.contracts — ToolSpec, ToolResult, AgentCapabilities."""

from __future__ import annotations

import pytest

from brain.kernel.contracts import (
    AgentCapabilities,
    CompiledContextItem,
    SafetyClass,
    ToolArgSchema,
    ToolErrorCode,
    ToolProvenance,
    ToolReturnSchema,
    ToolResult,
    ToolSpec,
)

# ---------------------------------------------------------------------------
# ToolSpec
# ---------------------------------------------------------------------------


def test_tool_spec_minimal():
    spec = ToolSpec(tool_id="vault.read", name="Read vault file")
    assert spec.tool_id == "vault.read"
    assert spec.safety_class == SafetyClass.READ_ONLY
    assert spec.idempotent is True
    assert spec.max_retries == 2
    assert spec.emit_trace is True


def test_tool_spec_network():
    spec = ToolSpec(
        tool_id="search.web",
        name="Web search",
        safety_class=SafetyClass.NETWORK,
    )
    assert spec.safety_class == SafetyClass.NETWORK


def test_tool_spec_is_allowed_no_allowlist():
    spec = ToolSpec(tool_id="vault.read", name="Read vault")
    assert spec.is_allowed_for_agent("any-agent")
    assert spec.is_allowed_for_agent("travel")


def test_tool_spec_is_allowed_with_allowlist():
    spec = ToolSpec(
        tool_id="booking.create",
        name="Create booking",
        allowlisted_agents=["travel"],
    )
    assert spec.is_allowed_for_agent("travel")
    assert not spec.is_allowed_for_agent("meeting-copilot")


def test_tool_spec_allows_wildcard_allowlist():
    spec = ToolSpec(
        tool_id="vision.analyze",
        name="Vision Analyzer",
        allowlisted_agents=["*"],
    )
    assert spec.is_allowed_for_agent("meeting-copilot")
    assert spec.is_allowed_for_agent("default")


def test_tool_spec_is_safe_for_mode():
    read_only = ToolSpec(tool_id="a.b", name="read", safety_class=SafetyClass.READ_ONLY)
    network = ToolSpec(tool_id="c.d", name="net", safety_class=SafetyClass.NETWORK)

    assert read_only.is_safe_for_mode("safe")
    assert not network.is_safe_for_mode("safe")
    assert network.is_safe_for_mode("normal")


def test_tool_spec_invalid_tool_id():
    with pytest.raises(Exception):
        ToolSpec(tool_id="INVALID SPACES", name="bad")


def test_tool_spec_contract_fingerprint_is_deterministic():
    first = ToolSpec(
        tool_id="calendar.sync",
        name="Calendar Sync",
        description="Sync calendar events.",
        safety_class=SafetyClass.NETWORK,
        args_schema=[
            ToolArgSchema(name="calendar_id", type="string", required=True),
            ToolArgSchema(name="limit", type="integer", required=False, default=10),
        ],
        returns_schema=ToolReturnSchema(type="object", description="Events"),
        requires_permission=["calendar.read"],
        allowlisted_agents=["planner"],
        metadata={
            "required_identity_scopes": ["tenant:personal", "calendar:read"],
            "side_effect_level": "network_read",
            "ignored_runtime_value": object(),
        },
    )
    second = ToolSpec(
        tool_id="calendar.sync",
        name="Calendar Sync",
        description="Sync calendar events.",
        safety_class=SafetyClass.NETWORK,
        args_schema=[
            ToolArgSchema(name="calendar_id", type="string", required=True),
            ToolArgSchema(name="limit", type="integer", required=False, default=10),
        ],
        returns_schema=ToolReturnSchema(type="object", description="Events"),
        requires_permission=["calendar.read"],
        allowlisted_agents=["planner"],
        metadata={
            "side_effect_level": "network_read",
            "ignored_runtime_value": object(),
            "required_identity_scopes": ["tenant:personal", "calendar:read"],
        },
    )

    assert first.contract_payload() == second.contract_payload()
    assert first.contract_fingerprint() == second.contract_fingerprint()
    assert first.contract_fingerprint().startswith("sha256:")


def test_tool_spec_contract_fingerprint_changes_for_schema_and_scope_changes():
    base = ToolSpec(
        tool_id="calendar.sync",
        name="Calendar Sync",
        safety_class=SafetyClass.NETWORK,
        args_schema=[ToolArgSchema(name="calendar_id", type="string", required=True)],
        metadata={"required_identity_scopes": ["calendar:read"]},
    )
    changed_schema = ToolSpec(
        tool_id="calendar.sync",
        name="Calendar Sync",
        safety_class=SafetyClass.NETWORK,
        args_schema=[ToolArgSchema(name="calendar_id", type="string", required=False)],
        metadata={"required_identity_scopes": ["calendar:read"]},
    )
    changed_scope = ToolSpec(
        tool_id="calendar.sync",
        name="Calendar Sync",
        safety_class=SafetyClass.NETWORK,
        args_schema=[ToolArgSchema(name="calendar_id", type="string", required=True)],
        metadata={"required_identity_scopes": ["calendar:write"]},
    )

    assert base.contract_fingerprint() != changed_schema.contract_fingerprint()
    assert base.contract_fingerprint() != changed_scope.contract_fingerprint()


# ---------------------------------------------------------------------------
# ToolResult
# ---------------------------------------------------------------------------


def test_tool_result_ok():
    r = ToolResult.ok("vault.read", {"content": "hello"}, latency_ms=12.5)
    assert r.success is True
    assert r.data["content"] == "hello"
    assert r.latency_ms == 12.5
    assert r.error_code is None
    assert r.call_id.startswith("tc_")


def test_tool_result_error():
    r = ToolResult.error(
        "search.web",
        ToolErrorCode.NETWORK_ERROR,
        "Connection refused",
        latency_ms=50.0,
        retries=2,
    )
    assert r.success is False
    assert r.error_code == ToolErrorCode.NETWORK_ERROR
    assert r.error_message == "Connection refused"
    assert r.retries == 2


def test_tool_result_provenance():
    prov = ToolProvenance(source_uri="file://vault/notes.md", freshness_s=300)
    r = ToolResult.ok("vault.read", {"text": "abc"}, provenance=prov)
    assert r.provenance.source_uri == "file://vault/notes.md"
    assert r.provenance.freshness_s == 300


def test_tool_result_is_json_serialisable():  # test-ok: smoke/integration coverage, see surrounding context
    import json

    r = ToolResult.ok("vault.read", {"key": "value"})
    json.dumps(r.model_dump())  # must not raise


# ---------------------------------------------------------------------------
# CompiledContextItem
# ---------------------------------------------------------------------------


def test_compiled_context_item_defaults():
    item = CompiledContextItem(pack_type="PreferencePack")
    assert item.item_id.startswith("ci_")
    assert item.priority == 50
    assert item.content == {}


def test_compiled_context_item_with_content():
    item = CompiledContextItem(
        pack_type="TripStatePack",
        content={"origin": "Delhi", "dest": "Paris"},
        content_text="Delhi to Paris",
        token_estimate=5,
        redaction_applied=["remove_pii"],
    )
    assert item.content["origin"] == "Delhi"
    assert item.token_estimate == 5
    assert "remove_pii" in item.redaction_applied


# ---------------------------------------------------------------------------
# AgentCapabilities
# ---------------------------------------------------------------------------


def test_agent_capabilities():
    caps = AgentCapabilities(
        agent_name="meeting-copilot",
        required_packs=["ConversationPack"],
        optional_packs=["IdentityPack"],
        tool_allowlist=["meeting.extract_actions", "meeting.summarize"],
        decision_keys=["support.meeting.extract"],
        safety_class_ceiling=SafetyClass.READ_ONLY,
    )
    assert caps.agent_name == "meeting-copilot"
    assert "ConversationPack" in caps.required_packs
    assert caps.safety_class_ceiling == SafetyClass.READ_ONLY
    assert len(caps.tool_allowlist) == 2
