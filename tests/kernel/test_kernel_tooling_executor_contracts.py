"""Tests for ToolExecutor audit and contract enforcement behavior."""

from __future__ import annotations

import json

import pytest

from brain.agent_identity import LocalIdentityIssuer, Scope, user_principal
from brain.kernel import (
    RunBudget,
    RunContext,
    ToolErrorCode,
    ToolExecutor,
    ToolPolicy,
    ToolRegistry,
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
