"""Tests for kernel ToolRegistry and ToolPolicy."""

from __future__ import annotations


import pytest

from brain.agent_identity import Scope
from brain.kernel import (
    PolicyAction,
    RunBudget,
    RunContext,
    ToolPolicy,
    ToolRegistry,
    required_identity_scopes_for_tool,
)
from brain.kernel.contracts import SafetyClass, ToolSpec


def _read_tool() -> ToolSpec:
    return ToolSpec(
        tool_id="vault.read",
        name="Read vault",
        safety_class=SafetyClass.READ_ONLY,
        idempotent=True,
        max_retries=0,
    )


def _network_tool() -> ToolSpec:
    return ToolSpec(
        tool_id="web.search",
        name="Web search",
        safety_class=SafetyClass.NETWORK,
        max_retries=0,
    )


def _destructive_tool() -> ToolSpec:
    return ToolSpec(
        tool_id="fs.delete",
        name="Delete file",
        safety_class=SafetyClass.DESTRUCTIVE,
        max_retries=0,
    )


@pytest.fixture()
def registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(_read_tool(), lambda path="": {"content": f"content of {path}"})
    reg.register(_network_tool(), lambda query="": {"results": [f"result for {query}"]})
    return reg


@pytest.fixture()
def ctx() -> RunContext:
    return RunContext.create(agent_name="test-agent", budget=RunBudget(max_tool_calls=10))


def test_registry_register_and_get(registry: ToolRegistry):
    spec = registry.get("vault.read")
    assert spec is not None
    assert spec.tool_id == "vault.read"


def test_registry_missing_returns_none(registry: ToolRegistry):
    assert registry.get("nonexistent.tool") is None


def test_registry_list_ids(registry: ToolRegistry):
    ids = registry.list_ids()
    assert "vault.read" in ids
    assert "web.search" in ids


def test_registry_filter_by_safety(registry: ToolRegistry):
    read_only = registry.filter_by_safety(SafetyClass.READ_ONLY)
    tool_ids = [s.tool_id for s in read_only]
    assert "vault.read" in tool_ids
    assert "web.search" not in tool_ids


def test_registry_filter_for_agent():
    reg = ToolRegistry()
    spec_all = ToolSpec(tool_id="tool.open", name="Open", safety_class=SafetyClass.READ_ONLY)
    spec_restricted = ToolSpec(
        tool_id="tool.restricted",
        name="Restricted",
        safety_class=SafetyClass.LOCAL_WRITE,
        allowlisted_agents=["admin-agent"],
    )
    reg.register(spec_all, lambda: {})
    reg.register(spec_restricted, lambda: {})

    available = reg.filter_for_agent("normal-agent")
    ids = [s.tool_id for s in available]
    assert "tool.open" in ids
    assert "tool.restricted" not in ids

    admin_available = reg.filter_for_agent("admin-agent")
    ids2 = [s.tool_id for s in admin_available]
    assert "tool.restricted" in ids2


def test_registry_unregister(registry: ToolRegistry):
    assert "vault.read" in registry
    registry.unregister("vault.read")
    assert "vault.read" not in registry


def test_registry_len(registry: ToolRegistry):
    assert len(registry) == 2


def test_registry_contract_status_detects_mutated_spec(registry: ToolRegistry):
    before = registry.contract_status("vault.read")
    assert before["status"] == "matched"
    assert before["mismatch"] is False

    spec = registry.get("vault.read")
    assert spec is not None
    spec.description = "Changed after registration."

    after = registry.contract_status("vault.read")
    assert after["status"] == "mismatch"
    assert after["mismatch"] is True
    assert after["current_fingerprint"] != after["registered_fingerprint"]


def test_policy_allow_read_only_normal_mode():
    policy = ToolPolicy.normal()
    spec = _read_tool()
    decision = policy.evaluate(spec, "any-agent", {})
    assert decision.action == PolicyAction.ALLOW
    assert decision.allowed


def test_policy_deny_network_in_safe_mode():
    policy = ToolPolicy.safe_mode()
    spec = _network_tool()
    decision = policy.evaluate(spec, "any-agent", {})
    assert decision.action == PolicyAction.DENY
    assert not decision.allowed


def test_policy_allow_read_only_in_safe_mode():
    policy = ToolPolicy.safe_mode()
    spec = _read_tool()
    decision = policy.evaluate(spec, "any-agent", {})
    assert decision.allowed


def test_policy_destructive_requires_approval():
    policy = ToolPolicy.normal()
    spec = _destructive_tool()
    decision = policy.evaluate(spec, "admin", {})
    assert decision.action == PolicyAction.REQUIRE_APPROVAL
    assert not decision.allowed


def test_policy_approved_tool_override_allows_destructive_tool():
    policy = ToolPolicy.normal(approved_tools={"fs.delete"})
    spec = _destructive_tool()
    decision = policy.evaluate(spec, "admin", {})
    assert decision.action == PolicyAction.ALLOW
    assert decision.allowed


def test_policy_approval_override_does_not_bypass_safe_mode():
    policy = ToolPolicy(
        safety_mode="safe",
        approved_tools={"fs.delete"},
        network_allowed=False,
    )
    spec = _destructive_tool()

    decision = policy.evaluate(spec, "admin", {})

    assert decision.action == PolicyAction.DENY
    assert not decision.allowed
    assert "only read_only tools" in decision.reason


def test_policy_blocked_tool():
    policy = ToolPolicy.normal(blocked_tools={"vault.read"})
    spec = _read_tool()
    decision = policy.evaluate(spec, "any-agent", {})
    assert decision.action == PolicyAction.DENY


def test_policy_allowed_tools_whitelist():
    policy = ToolPolicy.normal(allowed_tools={"vault.read"})
    read_spec = _read_tool()
    net_spec = _network_tool()
    assert policy.evaluate(read_spec, "agent", {}).allowed
    assert not policy.evaluate(net_spec, "agent", {}).allowed


def test_policy_agent_allowlist_on_spec():
    policy = ToolPolicy.normal()
    spec = ToolSpec(
        tool_id="admin.nuke",
        name="Nuke",
        safety_class=SafetyClass.LOCAL_WRITE,
        allowlisted_agents=["admin-agent"],
    )
    assert not policy.evaluate(spec, "random-agent", {}).allowed
    assert policy.evaluate(spec, "admin-agent", {}).allowed


def test_required_identity_scopes_for_tool_maps_safety_permissions_and_metadata():
    spec = ToolSpec(
        tool_id="calendar.sync",
        name="Calendar sync",
        safety_class=SafetyClass.NETWORK,
        requires_permission=["calendar.read"],
        metadata={"required_identity_scopes": ["tenant:personal"]},
    )

    assert required_identity_scopes_for_tool(spec) == (
        "permission:calendar.read",
        "tenant:personal",
        "tools:network",
    )


def test_policy_identity_required_denies_missing_scope():
    policy = ToolPolicy.normal(identity_required=True)
    spec = _read_tool()

    decision = policy.evaluate(spec, "agent", {}, identity_scopes=())

    assert decision.action == PolicyAction.DENY
    assert not decision.allowed
    assert decision.gate_id == "identity:vault.read"
    assert decision.required_scopes == ("tools:read",)
    assert decision.missing_scopes == ("tools:read",)


def test_policy_identity_required_allows_matching_scope():
    policy = ToolPolicy.normal(identity_required=True)
    spec = _read_tool()

    decision = policy.evaluate(spec, "agent", {}, identity_scopes=[Scope.TOOLS_READ])

    assert decision.allowed


def test_policy_identity_required_denies_permission_scope_gap():
    policy = ToolPolicy.normal(identity_required=True)
    spec = ToolSpec(
        tool_id="calendar.sync",
        name="Calendar sync",
        safety_class=SafetyClass.NETWORK,
        requires_permission=["calendar.read"],
    )

    decision = policy.evaluate(spec, "agent", {}, identity_scopes=[Scope.TOOLS_NETWORK])

    assert not decision.allowed
    assert decision.missing_scopes == ("permission:calendar.read",)
