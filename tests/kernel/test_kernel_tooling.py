"""Tests for brain.kernel.tooling — ToolRegistry, ToolExecutor, ToolPolicy."""

from __future__ import annotations

import json
import time

import pytest

from brain.agent_identity import LocalIdentityIssuer, Scope, user_principal
from brain.kernel import (
    PolicyAction,
    RunBudget,
    RunContext,
    ToolErrorCode,
    ToolExecutor,
    ToolPolicy,
    ToolRegistry,
    required_identity_scopes_for_tool,
)
from brain.kernel.contracts import SafetyClass, ToolSpec

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# ToolRegistry
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# ToolPolicy
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# ToolExecutor
# ---------------------------------------------------------------------------


def test_executor_success(registry: ToolRegistry, ctx: RunContext):
    executor = ToolExecutor(registry, ToolPolicy.normal())
    result = executor.execute(ctx, "vault.read", {"path": "notes.md"})
    assert result.success
    assert result.data["content"] == "content of notes.md"
    assert ctx.budget.tool_calls_used == 1


def test_executor_missing_tool(registry: ToolRegistry, ctx: RunContext):
    executor = ToolExecutor(registry, ToolPolicy.normal())
    result = executor.execute(ctx, "nonexistent.tool", {})
    assert not result.success
    assert result.error_code == ToolErrorCode.NOT_FOUND


def test_executor_policy_deny(registry: ToolRegistry, ctx: RunContext):
    executor = ToolExecutor(registry, ToolPolicy.safe_mode())
    result = executor.execute(ctx, "web.search", {"query": "test"})
    assert not result.success
    assert result.error_code == ToolErrorCode.PERMISSION_DENIED


def test_executor_policy_identity_denial_does_not_consume_budget(registry: ToolRegistry):
    ctx = RunContext.create(agent_name="planner", budget=RunBudget(max_tool_calls=5))
    executor = ToolExecutor(registry, ToolPolicy.normal(identity_required=True))

    result = executor.execute(ctx, "vault.read", {"path": "notes.md"})

    assert not result.success
    assert result.error_code == ToolErrorCode.PERMISSION_DENIED
    assert "missing required scopes" in result.error_message
    assert ctx.budget.tool_calls_used == 0


def test_executor_identity_required_allows_attached_matching_scope(registry: ToolRegistry):
    ctx = RunContext.create(agent_name="planner", budget=RunBudget(max_tool_calls=5))
    issuer = LocalIdentityIssuer.from_secret("test-secret", key_id="test-key")
    claim = issuer.mint(
        subject="agent:secondbrain/planner@0.1.0",
        run_id=ctx.run_id,
        scopes=[Scope.TOOLS_READ],
    )
    ctx.attach_agent_identity(claim)
    executor = ToolExecutor(registry, ToolPolicy.normal(identity_required=True))

    result = executor.execute(ctx, "vault.read", {"path": "notes.md"})

    assert result.success
    assert ctx.budget.tool_calls_used == 1


def test_executor_budget_exceeded(registry: ToolRegistry):
    ctx = RunContext.create(budget=RunBudget(max_tool_calls=0))
    executor = ToolExecutor(registry, ToolPolicy.normal())
    result = executor.execute(ctx, "vault.read", {})
    assert not result.success
    assert result.error_code == ToolErrorCode.BUDGET_EXCEEDED


def test_executor_audits_denied_and_approval_required_calls(test_env):
    _ = test_env
    from brain.config import get_settings
    from brain.state import EventLog, run_migrations

    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)

    reg = ToolRegistry()
    reg.register(_network_tool(), lambda query="": {"results": [query]})
    reg.register(_destructive_tool(), lambda: {"ok": True})

    deny_ctx = RunContext.create(
        agent_name="test-agent",
        session_id="kernel_deny",
        budget=RunBudget(max_tool_calls=5),
    )
    deny_executor = ToolExecutor(reg, ToolPolicy.safe_mode(), event_log=event_log)
    deny_result = deny_executor.execute(deny_ctx, "web.search", {"query": "test"})
    assert not deny_result.success

    approval_ctx = RunContext.create(
        agent_name="test-agent",
        session_id="kernel_approval",
        budget=RunBudget(max_tool_calls=5),
    )
    approval_executor = ToolExecutor(reg, ToolPolicy.normal(), event_log=event_log)
    approval_result = approval_executor.execute(approval_ctx, "fs.delete", {})
    assert not approval_result.success

    denied_rows = event_log.list_tool_calls(
        session_id="kernel_deny", tool_name="web.search", limit=5
    )
    approval_rows = event_log.list_tool_calls(
        session_id="kernel_approval", tool_name="fs.delete", limit=5
    )
    assert denied_rows and approval_rows
    assert denied_rows[0]["status"] == "denied"
    assert approval_rows[0]["status"] == "approval_required"

    denied_meta = json.loads(str(denied_rows[0].get("metadata_json") or "{}"))
    approval_meta = json.loads(str(approval_rows[0].get("metadata_json") or "{}"))
    assert denied_meta["approval_outcome"] == "denied"
    assert denied_meta["result_status"] == "denied"
    assert approval_meta["approval_outcome"] == "required"
    assert approval_meta["result_status"] == "approval_required"
    assert approval_meta["tool_contract_fingerprint"].startswith("sha256:")
    assert approval_meta["tool_contract_registered_fingerprint"].startswith("sha256:")
    assert approval_meta["tool_contract_status"] == "matched"
    assert approval_meta["tool_contract_enforcement"] == "observe"
    assert approval_meta["tool_contract_mismatch"] is False


def test_executor_observes_contract_mismatch_without_blocking_read_only_tool(test_env):
    _ = test_env
    from brain.config import get_settings
    from brain.state import EventLog, run_migrations

    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)

    reg = ToolRegistry()
    spec = _read_tool()
    reg.register(spec, lambda path="": {"content": f"content of {path}"})
    spec.description = "Changed after registration."
    ctx = RunContext.create(
        agent_name="test-agent",
        session_id="kernel_contract_observe",
        budget=RunBudget(max_tool_calls=5),
    )
    executor = ToolExecutor(
        reg,
        ToolPolicy.normal(),
        event_log=event_log,
        contract_enforcement="observe",
    )

    result = executor.execute(ctx, "vault.read", {"path": "notes.md"})

    assert result.success
    assert ctx.budget.tool_calls_used == 1
    rows = event_log.list_tool_calls(
        session_id="kernel_contract_observe", tool_name="vault.read", limit=5
    )
    metadata = json.loads(str(rows[0].get("metadata_json") or "{}"))
    assert metadata["tool_contract_status"] == "mismatch"
    assert metadata["tool_contract_mismatch"] is True


def test_executor_enforces_contract_mismatch_for_high_risk_tool_without_budget_use(test_env):
    _ = test_env
    from brain.config import get_settings
    from brain.state import EventLog, run_migrations

    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)

    reg = ToolRegistry()
    spec = _network_tool()
    called = {"value": False}

    def tool_fn(query=""):
        called["value"] = True
        return {"results": [query]}

    reg.register(spec, tool_fn)
    spec.description = "Changed after registration."
    ctx = RunContext.create(
        agent_name="test-agent",
        session_id="kernel_contract_enforce",
        budget=RunBudget(max_tool_calls=5),
    )
    executor = ToolExecutor(
        reg,
        ToolPolicy.normal(),
        event_log=event_log,
        contract_enforcement="enforce",
    )

    result = executor.execute(ctx, "web.search", {"query": "test"})

    assert not result.success
    assert result.error_code == ToolErrorCode.PERMISSION_DENIED
    assert "contract fingerprint changed" in result.error_message
    assert called["value"] is False
    assert ctx.budget.tool_calls_used == 0
    rows = event_log.list_tool_calls(
        session_id="kernel_contract_enforce", tool_name="web.search", limit=5
    )
    assert rows[0]["status"] == "denied"
    metadata = json.loads(str(rows[0].get("metadata_json") or "{}"))
    assert metadata["approval_outcome"] == "denied"
    assert metadata["tool_contract_status"] == "mismatch"
    assert metadata["tool_contract_enforcement"] == "enforce"
    assert metadata["tool_contract_mismatch"] is True


def test_executor_enforces_unapproved_persisted_contract_baseline_for_high_risk_tool(
    test_env,
):
    _ = test_env
    from brain.config import get_settings
    from brain.runtime.tool_contract_baselines import ToolContractBaselineStore
    from brain.state import EventLog, run_migrations

    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    baseline_store = ToolContractBaselineStore(settings.paths.db_path)

    reg = ToolRegistry()
    spec = _network_tool()
    called = {"value": False}

    def tool_fn(query=""):
        called["value"] = True
        return {"results": [query]}

    reg.register(spec, tool_fn)
    ctx = RunContext.create(
        agent_name="test-agent",
        session_id="kernel_contract_baseline_new",
        budget=RunBudget(max_tool_calls=5),
    )
    executor = ToolExecutor(
        reg,
        ToolPolicy.normal(),
        event_log=event_log,
        contract_enforcement="enforce",
        contract_baseline_store=baseline_store,
    )

    result = executor.execute(ctx, "web.search", {"query": "test"})

    assert not result.success
    assert result.error_code == ToolErrorCode.PERMISSION_DENIED
    assert "no approved baseline" in result.error_message
    assert called["value"] is False
    assert ctx.budget.tool_calls_used == 0
    rows = event_log.list_tool_calls(
        session_id="kernel_contract_baseline_new", tool_name="web.search", limit=5
    )
    metadata = json.loads(str(rows[0].get("metadata_json") or "{}"))
    assert metadata["tool_contract_status"] == "new"
    assert metadata["tool_contract_startup_status"] == "matched"
    assert metadata["tool_contract_baseline_status"] == "new"
    assert metadata["tool_contract_baseline_unapproved"] is True


def test_executor_enforces_persisted_contract_baseline_mismatch_without_startup_drift(
    test_env,
):
    _ = test_env
    from brain.config import get_settings
    from brain.runtime.tool_contract_baselines import (
        ToolContractBaselineStore,
        ToolContractSnapshot,
    )
    from brain.state import run_migrations

    settings = get_settings()
    run_migrations(settings.paths.db_path)
    baseline_store = ToolContractBaselineStore(settings.paths.db_path)

    reg = ToolRegistry()
    spec = _network_tool()
    reg.register(spec, lambda query="": {"results": [query]})
    baseline_store.approve(
        ToolContractSnapshot(
            surface="kernel",
            tool_name="web.search",
            contract_fingerprint="sha256:previously-approved",
            contract_payload={"tool_id": "web.search", "version": "old"},
            safety_class=spec.safety_class.value,
            side_effect_level=spec.safety_class.value,
            source="test",
        ),
        approved_by="pytest",
    )
    ctx = RunContext.create(
        agent_name="test-agent",
        session_id="kernel_contract_baseline_mismatch",
        budget=RunBudget(max_tool_calls=5),
    )
    executor = ToolExecutor(
        reg,
        ToolPolicy.normal(),
        contract_enforcement="enforce",
        contract_baseline_store=baseline_store,
    )

    result = executor.execute(ctx, "web.search", {"query": "test"})

    assert not result.success
    assert result.error_code == ToolErrorCode.PERMISSION_DENIED
    assert "approved baseline" in result.error_message
    status = executor._contract_status("web.search", spec)
    assert status["startup_status"] == "matched"
    assert status["baseline_status"] == "mismatch"
    assert status["approved_fingerprint"] == "sha256:previously-approved"


def test_executor_enforces_contract_mismatch_for_external_write_metadata(ctx: RunContext):
    reg = ToolRegistry()
    spec = ToolSpec(
        tool_id="external.send",
        name="External send",
        safety_class=SafetyClass.READ_ONLY,
        metadata={"side_effect_level": "external_write"},
    )
    called = {"value": False}

    def tool_fn():
        called["value"] = True
        return {"ok": True}

    reg.register(spec, tool_fn)
    spec.description = "Changed after registration."
    executor = ToolExecutor(reg, ToolPolicy.normal(), contract_enforcement="enforce")

    result = executor.execute(ctx, "external.send", {})

    assert not result.success
    assert result.error_code == ToolErrorCode.PERMISSION_DENIED
    assert called["value"] is False
    assert ctx.budget.tool_calls_used == 0


def test_executor_includes_agent_identity_metadata_in_audit_log(test_env):
    _ = test_env
    from brain.config import get_settings
    from brain.state import EventLog, run_migrations

    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)

    reg = ToolRegistry()
    reg.register(_read_tool(), lambda path="": {"content": f"content of {path}"})

    ctx = RunContext.create(
        agent_name="planner",
        session_id="kernel_identity",
        user_sid="user-123",
        budget=RunBudget(max_tool_calls=5),
    )
    issuer = LocalIdentityIssuer.from_secret("test-secret", key_id="test-key")
    claim = issuer.mint(
        subject="agent:secondbrain/planner@0.1.0",
        run_id=ctx.run_id,
        session_id=ctx.session_id,
        principal_chain=[user_principal(ctx.user_sid)],
        scopes=[Scope.TOOLS_READ],
    )
    ctx.attach_agent_identity(claim)

    executor = ToolExecutor(reg, ToolPolicy.normal(), event_log=event_log)
    result = executor.execute(ctx, "vault.read", {"path": "notes.md"})

    assert result.success
    rows = event_log.list_tool_calls(session_id="kernel_identity", tool_name="vault.read", limit=5)
    assert rows
    metadata = json.loads(str(rows[0].get("metadata_json") or "{}"))
    assert metadata["agent_identity_claim_hash"] == claim.claim_hash
    assert metadata["agent_identity_subject"] == claim.subject
    assert metadata["agent_identity_scopes"] == ["tools:read"]
    assert metadata["agent_identity_delegation_depth"] == 0


def test_executor_no_callable(ctx: RunContext):
    reg = ToolRegistry()
    spec = ToolSpec(tool_id="a.b", name="No fn", safety_class=SafetyClass.READ_ONLY)
    reg.register(spec)  # no callable
    executor = ToolExecutor(reg, ToolPolicy.normal())
    result = executor.execute(ctx, "a.b", {})
    assert not result.success
    assert result.error_code == ToolErrorCode.NOT_FOUND
    assert ctx.budget.tool_calls_used == 0


def test_executor_refuses_unavailable_tool_without_consuming_budget(ctx: RunContext):
    reg = ToolRegistry()
    called = {"value": False}

    def tool_fn():
        called["value"] = True
        return {"ok": True}

    spec = ToolSpec(tool_id="api.call", name="API call", safety_class=SafetyClass.READ_ONLY)
    reg.register(spec, tool_fn, check_fn=lambda: False)
    executor = ToolExecutor(reg, ToolPolicy.normal())

    result = executor.execute(ctx, "api.call", {})

    assert not result.success
    assert result.error_code == ToolErrorCode.UNAVAILABLE
    assert "not available" in result.error_message
    assert called["value"] is False
    assert ctx.budget.tool_calls_used == 0


def test_executor_override_fn(registry: ToolRegistry, ctx: RunContext):
    executor = ToolExecutor(registry, ToolPolicy.normal())
    result = executor.execute(
        ctx,
        "vault.read",
        {"path": "x"},
        override_fn=lambda path="": {"content": "overridden"},
    )
    assert result.success
    assert result.data["content"] == "overridden"


def test_executor_retries_on_failure():
    reg = ToolRegistry()
    call_count = {"n": 0}

    def flaky_fn(**kwargs):
        call_count["n"] += 1
        if call_count["n"] < 3:
            raise ValueError("transient error")
        return {"ok": True}

    spec = ToolSpec(
        tool_id="flaky.tool", name="Flaky", safety_class=SafetyClass.READ_ONLY, max_retries=3
    )
    reg.register(spec, flaky_fn)

    ctx = RunContext.create(budget=RunBudget(max_tool_calls=5))
    executor = ToolExecutor(reg, ToolPolicy.normal())
    result = executor.execute(ctx, "flaky.tool", {})
    assert result.success
    assert call_count["n"] == 3  # failed twice, succeeded on third


def test_executor_all_retries_exhausted():
    reg = ToolRegistry()

    def always_fails(**kwargs):
        raise RuntimeError("always bad")

    spec = ToolSpec(
        tool_id="bad.tool", name="Bad", safety_class=SafetyClass.READ_ONLY, max_retries=2
    )
    reg.register(spec, always_fails)

    ctx = RunContext.create(budget=RunBudget(max_tool_calls=5))
    executor = ToolExecutor(reg, ToolPolicy.normal())
    result = executor.execute(ctx, "bad.tool", {})
    assert not result.success
    assert result.error_code == ToolErrorCode.UNEXPECTED
    assert result.retries == 3  # 1 initial + 2 retries


def test_executor_enforces_tool_timeout_without_retries():
    reg = ToolRegistry()
    call_count = {"n": 0}

    def slow_tool():
        call_count["n"] += 1
        time.sleep(0.25)
        return {"ok": True}

    spec = ToolSpec(
        tool_id="slow.tool",
        name="Slow",
        safety_class=SafetyClass.READ_ONLY,
        timeout_ms=100,
        max_retries=3,
    )
    reg.register(spec, slow_tool)

    ctx = RunContext.create(budget=RunBudget(max_tool_calls=5))
    executor = ToolExecutor(reg, ToolPolicy.normal())
    result = executor.execute(ctx, "slow.tool", {})

    assert not result.success
    assert result.error_code == ToolErrorCode.TIMEOUT
    assert result.retries == 0
    assert call_count["n"] == 1
    assert ctx.budget.tool_calls_used == 1
    assert ctx.budget.latency_ms_used >= 100


def test_executor_trace_ids_attached(registry: ToolRegistry, ctx: RunContext):
    executor = ToolExecutor(registry, ToolPolicy.normal())
    result = executor.execute(ctx, "vault.read", {"path": "f"})
    assert result.trace_id == ctx.trace_id
    assert result.span_id != ""
