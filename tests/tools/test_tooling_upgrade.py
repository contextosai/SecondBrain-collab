from __future__ import annotations

import json
import mailbox
import subprocess
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from brain.agent.harness import AgentHarness
from brain.agent.tool_catalog import audit_tool_registry
from brain.agent.tools import AgentToolRegistry
from brain.background_sessions.file_checkpoints import FileCheckpointManager
from brain.cli._factory import get_event_log
from brain.config import get_settings
from brain.context_packs.service import ContextPackService
from brain.contracts import FunctionToolSpec
from brain.decisions import RuntimeDecisionStore
from brain.ingest.refinery import ContextRefineryService
from brain.kernel.contracts import SafetyClass
from brain.kernel.run_context import RunContext
from brain.kernel.tooling.registry import get_default_registry
from brain.kernel.tools.local_platform import (
    CalendarQueryRequest,
    ContextPackBuildRequest,
    DecisionEmitRequest,
    EmailDigestRequest,
    EvalRunRequest,
    GitHubPRReviewRequest,
    GitQueryRequest,
    LocalPlatformToolService,
    MemorySearchRequest,
    NotionSyncRequest,
    ObsidianCanvasReadRequest,
    ShellExecRequest,
    SlackMessageSearchRequest,
    TaskCreateRequest,
    TaskUpdateRequest,
    VaultWriteRequest,
    WebFetchRequest,
)
from brain.kernel.tools.platform_catalog import PLATFORM_TOOL_DEFINITIONS
from brain.memory import (
    LongTermMemory,
    MemoryPolicy,
    MemoryRetriever,
    MemorySemanticIndex,
    MemoryStore,
    content_hash,
)
from brain.policies import PermissionMode
from brain.runtime.tool_contract_baselines import ToolContractBaselineStore, ToolContractSnapshot
from brain.sandbox.models import SandboxResult
from brain.state import EventLog, run_migrations
from brain.tasks import AgentTaskStore

pytestmark = [pytest.mark.integration]


def _service(test_env) -> LocalPlatformToolService:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    return LocalPlatformToolService(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        task_store=AgentTaskStore(settings.paths.db_path),
        runtime_decision_store=RuntimeDecisionStore(settings.paths.db_path),
    )


def test_kernel_default_registry_registers_platform_tools(test_env):
    _ = test_env
    import brain.kernel.tooling.registry as registry_mod

    registry_mod._DEFAULT_REGISTRY = None
    ids = set(get_default_registry().list_ids())
    assert "vault.write" in ids
    assert "calendar.read" in ids
    assert "git.blame_context" in ids
    assert "git.file_history" in ids
    assert "github.pr_review" in ids
    assert "slack.message_search" in ids
    assert "email.digest" in ids
    assert "obsidian.canvas_read" in ids
    assert "notion.sync" in ids
    assert "shell.exec" in ids
    assert "agent.spawn" in ids
    assert "query.run" in ids
    assert "decision.emit" in ids
    assert "decisions.emit" in ids


def test_agent_registry_exposes_platform_tools(test_env):
    _ = test_env
    registry = AgentToolRegistry(
        settings=get_settings(),
        retriever=Mock(),
        event_log=get_event_log(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        enabled_tool_sets=["analytics"],
    )
    all_tools = registry.all_tools
    assert "vault_write" in all_tools
    assert "calendar_read" in all_tools
    assert "run_query" in all_tools
    assert "github_pr_review" in all_tools
    assert "slack_message_search" in all_tools
    assert "email_digest" in all_tools
    assert "obsidian_canvas_read" in all_tools
    assert "notion_sync" in all_tools
    assert all_tools["vault_write"].kernel_tool_id == "vault.write"
    assert all_tools["shell_exec"].metadata["risk_tags"] == ["write", "shell"]
    assert "context_pack.v1_compat" in all_tools["get_context_pack"].description


def test_function_tool_spec_contract_fingerprint_is_deterministic():
    first = FunctionToolSpec(
        name="calendar_search",
        description="Search calendar events.",
        parameters={
            "required": ["query"],
            "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
            "type": "object",
        },
        safety_class=SafetyClass.NETWORK,
        metadata={
            "side_effect_level": "network_read",
            "required_identity_scopes": ["calendar:read"],
            "runtime_only": object(),
        },
    )
    second = FunctionToolSpec(
        name="calendar_search",
        description="Search calendar events.",
        parameters={
            "type": "object",
            "properties": {"limit": {"type": "integer"}, "query": {"type": "string"}},
            "required": ["query"],
        },
        safety_class=SafetyClass.NETWORK,
        metadata={
            "required_identity_scopes": ["calendar:read"],
            "runtime_only": object(),
            "side_effect_level": "network_read",
        },
    )

    assert first.contract_payload() == second.contract_payload()
    assert first.contract_fingerprint() == second.contract_fingerprint()
    assert first.contract_fingerprint().startswith("sha256:")


def test_agent_registry_tool_contract_status_detects_drift(test_env):
    _ = test_env
    registry = AgentToolRegistry(
        settings=get_settings(),
        retriever=Mock(),
        event_log=get_event_log(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        enabled_tool_sets=["analytics"],
    )

    before = registry.tool_contract_status("local_search")
    assert before["status"] == "matched"
    registry.tools["local_search"].description = "Changed after startup."

    after = registry.tool_contract_status("local_search")
    assert after["status"] == "mismatch"
    assert after["current_fingerprint"] != after["registered_fingerprint"]

    rows = {
        row["name"]: row for row in registry.describe_tools(web_mode="off", include_deferred=True)
    }
    assert rows["local_search"]["contract_status"] == "mismatch"
    assert rows["local_search"]["contract_mismatch"] is True


def test_agent_registry_enforces_drifted_write_contract_before_execution(test_env):
    _ = test_env
    registry = AgentToolRegistry(
        settings=get_settings(),
        retriever=Mock(),
        event_log=get_event_log(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        permission_mode=PermissionMode.AUTO,
        enabled_tool_sets=["analytics"],
        contract_enforcement="enforce",
    )
    called = {"value": False}
    registry._deferred_tools["ingest_path"].fn = lambda _args: (
        called.__setitem__("value", True) or {}
    )
    registry._deferred_tools["ingest_path"].description = "Changed after startup."

    result = registry.run_with_context(
        "ingest_path",
        {"path": "vault"},
        run_context=RunContext(
            session_id="sess_contract_enforce",
            trace_id="trace_contract_enforce",
            permission_mode=PermissionMode.AUTO.value,
            web_mode="off",
        ),
        confirm_write=True,
    )

    assert result.status == "error"
    assert "contract fingerprint changed" in str(result.error)
    assert called["value"] is False
    assert "contract" in result.risk_tags
    assert "write" in result.risk_tags
    assert result.telemetry["tool_contract_status"] == "mismatch"
    assert result.telemetry["tool_contract_enforcement"] == "enforce"
    assert result.telemetry["tool_contract_mismatch"] is True


def test_agent_registry_enforce_mode_allows_drifted_read_only_contract(test_env):
    _ = test_env
    registry = AgentToolRegistry(
        settings=get_settings(),
        retriever=Mock(),
        event_log=get_event_log(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        enabled_tool_sets=["analytics"],
        contract_enforcement="enforce",
    )
    registry.retriever.search.return_value = []
    registry.tools["local_search"].description = "Changed after startup."

    result = registry.run_with_context(
        "local_search",
        {"query": "auth timeout", "top_k": 1},
        run_context=RunContext(
            session_id="sess_contract_read",
            trace_id="trace_contract_read",
            permission_mode=PermissionMode.ASK.value,
            web_mode="off",
        ),
    )

    assert result.status == "ok"
    assert result.telemetry["tool_contract_status"] == "mismatch"
    assert result.telemetry["tool_contract_enforcement"] == "enforce"


def test_agent_registry_enforces_unapproved_persisted_contract_baseline_for_write_tool(
    test_env,
):
    _ = test_env
    settings = get_settings()
    baseline_store = ToolContractBaselineStore(settings.paths.db_path)
    registry = AgentToolRegistry(
        settings=settings,
        retriever=Mock(),
        event_log=get_event_log(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        permission_mode=PermissionMode.AUTO,
        enabled_tool_sets=["analytics"],
        contract_enforcement="enforce",
        contract_baseline_store=baseline_store,
    )
    called = {"value": False}
    registry._deferred_tools["ingest_path"].fn = lambda _args: (
        called.__setitem__("value", True) or {}
    )

    result = registry.run_with_context(
        "ingest_path",
        {"path": "vault"},
        run_context=RunContext(
            session_id="sess_contract_baseline_new",
            trace_id="trace_contract_baseline_new",
            permission_mode=PermissionMode.AUTO.value,
            web_mode="off",
        ),
        confirm_write=True,
    )

    assert result.status == "error"
    assert "no approved baseline" in str(result.error)
    assert called["value"] is False
    assert result.telemetry["tool_contract_status"] == "new"
    assert result.telemetry["tool_contract_startup_status"] == "matched"
    assert result.telemetry["tool_contract_baseline_status"] == "new"
    assert result.telemetry["tool_contract_baseline_unapproved"] is True


def test_agent_registry_allows_approved_persisted_contract_baseline_for_write_tool(
    test_env,
):
    _ = test_env
    settings = get_settings()
    baseline_store = ToolContractBaselineStore(settings.paths.db_path)
    registry = AgentToolRegistry(
        settings=settings,
        retriever=Mock(),
        event_log=get_event_log(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        permission_mode=PermissionMode.AUTO,
        enabled_tool_sets=["analytics"],
        contract_enforcement="enforce",
        contract_baseline_store=baseline_store,
    )
    spec = registry._deferred_tools["ingest_path"]
    baseline_store.approve(
        ToolContractSnapshot(
            surface="runtime",
            tool_name="ingest_path",
            contract_fingerprint=spec.contract_fingerprint(),
            contract_payload=spec.contract_payload(),
            safety_class=spec.safety_class.value,
            side_effect_level="write",
            source="test",
        ),
        approved_by="pytest",
    )
    called = {"value": False}
    registry._deferred_tools["ingest_path"].fn = lambda _args: (
        called.__setitem__("value", True) or {"status": "ok", "output": {"ok": True}}
    )

    result = registry.run_with_context(
        "ingest_path",
        {"path": "vault", "dry_run": True},
        run_context=RunContext(
            session_id="sess_contract_baseline_allowed",
            trace_id="trace_contract_baseline_allowed",
            permission_mode=PermissionMode.AUTO.value,
            web_mode="off",
        ),
        confirm_write=True,
    )

    assert result.status == "ok"
    assert called["value"] is True
    assert result.telemetry["tool_contract_status"] == "matched"
    assert result.telemetry["tool_contract_baseline_status"] == "matched"


def test_chat_tool_surface_hides_config_disabled_platform_tools(test_env, monkeypatch):
    _ = test_env
    settings = get_settings()
    monkeypatch.setattr(settings.shell_exec, "enabled", False)
    monkeypatch.setattr(settings.web_fetch, "enabled", False)
    monkeypatch.setattr(settings.integrations, "notion_enabled", False)

    registry = AgentToolRegistry(
        settings=settings,
        retriever=Mock(),
        event_log=get_event_log(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        enabled_tool_sets=["analytics"],
    )

    schemas = registry.available_tool_schemas(web_mode="auto")
    schema_names = {item["name"] for item in schemas}
    described_names = {item["name"] for item in registry.describe_tools(web_mode="auto")}

    assert "shell_exec" not in schema_names
    assert "web_fetch" not in schema_names
    assert "notion_sync" not in schema_names
    assert "shell_exec" not in described_names
    assert "web_fetch" not in described_names
    assert "notion_sync" not in described_names


def test_superpower_tool_timeout_metadata_reaches_harness(test_env):
    _ = test_env
    provider = Mock()
    provider.name = "test"
    provider.model = "test-model"

    tools = Mock()
    tools.tools = {
        "superpower_generate": FunctionToolSpec(
            name="superpower_generate",
            description="",
            parameters={"type": "object", "properties": {}},
            metadata={"tool_timeout_s": 20, "retry_on_timeout": False},
        ),
        "local_search": FunctionToolSpec(
            name="local_search",
            description="",
            parameters={"type": "object", "properties": {}},
        ),
    }

    harness = AgentHarness(
        provider=provider,
        tools=tools,
        event_log=Mock(),
    )

    assert harness._tool_timeout_cap("superpower_generate") == 20.0
    assert harness._tool_timeout_retryable("superpower_generate") is False
    assert harness._tool_timeout_cap("local_search") == 45.0
    assert harness._tool_timeout_retryable("local_search") is True


def test_code_toolset_marks_superpower_timeout_metadata(test_env):
    _ = test_env
    registry = AgentToolRegistry(
        settings=get_settings(),
        retriever=Mock(),
        event_log=get_event_log(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        enabled_tool_sets=["code"],
    )

    all_tools = registry.all_tools
    assert all_tools["superpower_generate"].metadata["tool_timeout_s"] == 20
    assert all_tools["superpower_refactor"].metadata["tool_timeout_s"] == 20
    assert all_tools["superpower_code_review"].metadata["tool_timeout_s"] == 20
    assert all_tools["superpower_generate"].metadata["retry_on_timeout"] is False
    assert all_tools["superpower_refactor"].metadata["retry_on_timeout"] is False
    assert all_tools["superpower_code_review"].metadata["retry_on_timeout"] is False


def test_superpower_refactor_suggest_mode_is_not_treated_as_write(test_env):
    _ = test_env
    registry = AgentToolRegistry(
        settings=get_settings(),
        retriever=Mock(),
        event_log=get_event_log(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        enabled_tool_sets=["code"],
    )

    assert (
        registry._is_write_call(
            "superpower_refactor",
            {"path": "brain/agent/callbacks.py", "instruction": "fix signature"},
        )
        is False
    )
    assert (
        registry._is_write_call(
            "superpower_refactor",
            {
                "path": "brain/agent/callbacks.py",
                "instruction": "fix signature",
                "approval_mode": "auto-edit",
            },
        )
        is True
    )


def test_superpower_generate_codex_suggest_mode_is_not_treated_as_write(test_env):
    _ = test_env
    registry = AgentToolRegistry(
        settings=get_settings(),
        retriever=Mock(),
        event_log=get_event_log(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        enabled_tool_sets=["code"],
    )

    assert (
        registry._is_write_call(
            "superpower_generate",
            {"task": "explain the module", "provider": "codex"},
        )
        is False
    )
    assert (
        registry._is_write_call(
            "superpower_generate",
            {"task": "implement a small change"},
        )
        is False
    )
    assert (
        registry._is_write_call(
            "superpower_generate",
            {"task": "apply the fix", "provider": "codex", "approval_mode": "auto-edit"},
        )
        is True
    )
    assert (
        registry._is_write_call(
            "superpower_generate",
            {"task": "apply the fix", "approval_mode": "auto-edit"},
        )
        is True
    )
    assert (
        registry._is_write_call(
            "superpower_generate",
            {"task": "write generated code", "output_path": "tmp/generated.py"},
        )
        is True
    )


def test_bridge_tool_safety_class_uses_surface_contract(test_env):
    _ = test_env
    registry = AgentToolRegistry(
        settings=get_settings(),
        retriever=Mock(),
        event_log=get_event_log(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        enabled_tool_sets=["code"],
    )

    assert (
        registry._get_tool_safety_class(
            "superpower_refactor",
            {"path": "brain/agent/callbacks.py", "instruction": "fix signature"},
        )
        == "READ_ONLY"
    )
    assert (
        registry._get_tool_safety_class(
            "superpower_refactor",
            {
                "path": "brain/agent/callbacks.py",
                "instruction": "fix signature",
                "approval_mode": "auto-edit",
            },
        )
        == "LOCAL_WRITE"
    )


def test_http_tool_safety_class_uses_surface_contract(test_env):
    _ = test_env
    registry = AgentToolRegistry(
        settings=get_settings(),
        retriever=Mock(),
        event_log=get_event_log(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        enabled_tool_sets=["workflow", "http"],
    )

    assert (
        registry._get_tool_safety_class(
            "http_request",
            {"url": "https://example.invalid", "method": "GET"},
        )
        == "READ_ONLY"
    )
    assert (
        registry._get_tool_safety_class(
            "http_request",
            {"url": "https://example.invalid", "method": "POST"},
        )
        == "LOCAL_WRITE"
    )


def test_describe_tools_marks_bridge_tools_as_mixed(test_env):
    _ = test_env
    registry = AgentToolRegistry(
        settings=get_settings(),
        retriever=Mock(),
        event_log=get_event_log(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        enabled_tool_sets=["code"],
    )

    rows = {
        row["name"]: row for row in registry.describe_tools(web_mode="auto", include_deferred=True)
    }

    assert rows["superpower_refactor"]["kind"] == "mixed"
    assert rows["superpower_refactor"]["status"] == "mixed"
    assert "Codex suggest is read-only" in rows["superpower_refactor"]["note"]
    assert rows["superpower_generate"]["kind"] == "mixed"
    assert rows["superpower_generate"]["status"] == "mixed"
    assert rows["superpower_generate"]["capability"]["read_only"] is None


def test_describe_tools_marks_http_and_mcp_tools_as_mixed(test_env):
    _ = test_env
    registry = AgentToolRegistry(
        settings=get_settings(),
        retriever=Mock(),
        event_log=get_event_log(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        enabled_tool_sets=["workflow", "http", "mcp"],
    )

    rows = {
        row["name"]: row for row in registry.describe_tools(web_mode="auto", include_deferred=True)
    }

    assert rows["http_request"]["kind"] == "mixed"
    assert rows["http_request"]["status"] == "mixed"
    assert "read methods enabled" in rows["http_request"]["note"]
    assert rows["http_profile_request"]["kind"] == "mixed"
    assert rows["openapi_invoke"]["kind"] == "mixed"
    assert rows["mcp_call_tool"]["kind"] == "mixed"
    assert rows["mcp_call_tool"]["status"] == "mixed"
    assert rows["mcp_call_tool"]["capability"]["read_only"] is None


def test_http_profile_tools_use_metadata_transport(test_env):
    _ = test_env
    registry = AgentToolRegistry(
        settings=get_settings(),
        retriever=Mock(),
        event_log=get_event_log(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        enabled_tool_sets=["http"],
    )

    rows = {
        row["name"]: row for row in registry.describe_tools(web_mode="auto", include_deferred=True)
    }

    assert rows["http_profile_request"]["capability"]["transport"] == "http_profile"
    assert rows["openapi_invoke"]["capability"]["transport"] == "http_profile"


def test_describe_tools_reflects_plan_mode_for_bridge_tools(test_env):
    _ = test_env
    registry = AgentToolRegistry(
        settings=get_settings(),
        retriever=Mock(),
        event_log=get_event_log(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        permission_mode=PermissionMode.PLAN,
        enabled_tool_sets=["code"],
    )

    rows = {
        row["name"]: row for row in registry.describe_tools(web_mode="auto", include_deferred=True)
    }

    assert rows["superpower_refactor"]["status"] == "mixed"
    assert "blocked in plan mode" in rows["superpower_refactor"]["note"]
    assert rows["superpower_generate"]["status"] == "mixed"
    assert "Claude plan is read-only" in rows["superpower_generate"]["note"]


def test_describe_tools_reflects_plan_mode_for_http_and_mcp_tools(test_env):
    _ = test_env
    registry = AgentToolRegistry(
        settings=get_settings(),
        retriever=Mock(),
        event_log=get_event_log(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        permission_mode=PermissionMode.PLAN,
        enabled_tool_sets=["workflow", "http", "mcp"],
    )

    rows = {
        row["name"]: row for row in registry.describe_tools(web_mode="auto", include_deferred=True)
    }

    assert rows["http_request"]["status"] == "mixed"
    assert "mutating methods blocked" in rows["http_request"]["note"]
    assert rows["openapi_invoke"]["status"] == "mixed"
    assert "mutating operations blocked" in rows["openapi_invoke"]["note"]
    assert rows["mcp_call_tool"]["status"] == "mixed"
    assert "mutating tools blocked" in rows["mcp_call_tool"]["note"]


def test_platform_catalog_is_single_source_for_agent_and_kernel_specs(test_env):
    service = _service(test_env)
    definition = next(item for item in PLATFORM_TOOL_DEFINITIONS if item.name == "vault_write")
    function_spec = definition.to_function_spec(service)
    assert isinstance(function_spec, FunctionToolSpec)
    kernel_spec = function_spec.to_kernel_spec(
        tool_id=definition.kernel_tool_id,
        name=definition.display_name,
    )
    assert function_spec.kernel_tool_id == kernel_spec.tool_id
    assert kernel_spec.name == "Vault Write"
    assert any(arg.name == "path" and arg.required for arg in kernel_spec.args_schema)


def test_tool_audit_classifies_new_platform_tools(test_env):
    _ = test_env
    registry = AgentToolRegistry(
        settings=get_settings(),
        retriever=Mock(),
        event_log=get_event_log(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        enabled_tool_sets=["analytics"],
    )
    report = audit_tool_registry(list(registry.all_tools))
    uncategorized = set(report["uncategorized"])
    out_of_scope = set(report["out_of_scope"])
    assert "github_pr_review" not in uncategorized
    assert "slack_message_search" not in uncategorized
    assert "email_digest" not in uncategorized
    assert "obsidian_canvas_read" not in uncategorized
    assert "duckdb_query" not in uncategorized
    assert "shell_exec" in out_of_scope
    assert "notion_sync" in out_of_scope


def test_agent_get_context_pack_uses_service_compiler_shape(test_env, tmp_path):
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    doc_path = tmp_path / "tool-pack.md"
    doc_path.write_text(
        "# Runtime Notes\n\n"
        "The repo path is /path/to/repo.\n\n"
        "```bash\n"
        "uv run alembic upgrade head\n"
        "```\n",
        encoding="utf-8",
    )
    refinery = ContextRefineryService(
        settings.paths.db_path,
        ingest_settings=settings.ingest,
        scoring_settings=settings.scoring,
        promotion_settings=settings.promotion,
    )
    refinery.pipeline(str(doc_path))

    registry = AgentToolRegistry(
        settings=settings,
        retriever=SimpleNamespace(search=lambda query, top_k=5: []),
        event_log=get_event_log(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
    )
    result = registry._get_context_pack(
        {
            "query_or_intent": "How do I run the migration workflow and what is the repo path?",
            "top_k": 5,
            "memory_preferences": ["Prefer concise answers"],
        }
    )
    pack = result["context_pack"]
    assert pack["schema_version"] == "context_pack.v1_compat"
    anchors = [fact["source_anchor"] for fact in pack["relevant_facts"]]
    assert any(anchor.startswith("fact://") for anchor in anchors)
    assert any(anchor.startswith("workflow://") for anchor in anchors)
    assert "Prefer concise answers" in pack["preferences"]


def test_vault_write_blocks_traversal_and_supports_section_ops(test_env):
    service = _service(test_env)
    try:
        service.vault_write(
            VaultWriteRequest(operation="write_markdown", path="../escape.md", body="nope")
        )
    except ValueError as exc:
        assert "escapes allowed root" in str(exc)
    else:
        raise AssertionError("Traversal should fail")

    created = service.vault_write(
        VaultWriteRequest(
            operation="create_markdown",
            path="notes/decision.md",
            title="Decision",
            body="Initial body",
            dry_run=True,
        )
    )
    assert created.dry_run is True
    assert not Path(created.path).exists()

    written = service.vault_write(
        VaultWriteRequest(
            operation="create_markdown",
            path="notes/decision.md",
            title="Decision",
            body="Initial body",
            conflict_mode="overwrite",
        )
    )
    assert Path(written.path).exists()
    assert written.checkpoint_id
    checkpoint = FileCheckpointManager(get_settings().paths.state_dir).get_checkpoint(
        written.checkpoint_id
    )
    assert checkpoint.entries[0].kind == "missing"

    appended = service.vault_write(
        VaultWriteRequest(
            operation="append_markdown",
            path="notes/decision.md",
            section_heading="Follow Up",
            body="Track rollout",
        )
    )
    text = Path(appended.path).read_text(encoding="utf-8")
    assert "## Follow Up" in text

    replaced = service.vault_write(
        VaultWriteRequest(
            operation="replace_section",
            path="notes/decision.md",
            section_heading="Follow Up",
            body="Updated action",
        )
    )
    replaced_text = Path(replaced.path).read_text(encoding="utf-8")
    assert "Updated action" in replaced_text
    assert "Track rollout" not in replaced_text


def test_calendar_read_parses_recurrence(test_env, tmp_path):
    _ = test_env
    ics = tmp_path / "calendar.ics"
    ics.write_text(
        "\n".join(
            [
                "BEGIN:VCALENDAR",
                "BEGIN:VEVENT",
                "SUMMARY:Team Sync",
                "DTSTART:20260306T090000",
                "DTEND:20260306T093000",
                "RRULE:FREQ=DAILY;COUNT=3",
                "ATTENDEE:mailto:alice@example.com",
                "LOCATION:Room 1",
                "END:VEVENT",
                "END:VCALENDAR",
            ]
        ),
        encoding="utf-8",
    )
    service = _service(test_env)
    result = service.calendar_read(
        CalendarQueryRequest(paths=[str(ics)], start_at="2026-03-06T00:00:00+00:00")
    )
    assert len(result.events) == 3
    assert result.events[0].attendees == ["alice@example.com"]


def test_git_blame_context_works_on_temp_repo(test_env, tmp_path):
    _ = test_env
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
    note = repo / "note.md"
    note.write_text("line1\nline2\n", encoding="utf-8")
    subprocess.run(["git", "add", "note.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "add note"], cwd=repo, check=True, capture_output=True)

    service = _service(test_env)
    history = service.git_file_history(GitQueryRequest(path=str(note), limit=5))
    blame = service.git_line_blame(GitQueryRequest(path=str(note), start_line=1, end_line=1))
    assert history["commits"][0]["summary"] == "add note"
    assert blame["lines"][0]["author"] == "Test User"


def test_github_pr_review_summarizes_local_diff(test_env, tmp_path):
    _ = test_env
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
    source = repo / "app.py"
    source.write_text("print('v1')\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "baseline"], cwd=repo, check=True, capture_output=True)
    source.write_text("print('v2')\n# TODO add validation\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "update app"], cwd=repo, check=True, capture_output=True)

    service = _service(test_env)
    review = service.github_pr_review(
        GitHubPRReviewRequest(repo_path=str(repo), base_ref="HEAD~1", head_ref="HEAD")
    )
    assert review["mode"] == "local_git"
    assert "app.py" in review["changed_files"]
    assert "code_changed_without_tests" in review["risk_flags"]


def test_shell_exec_respects_policy_and_timeout(test_env, tmp_path):
    service = _service(test_env)
    service.settings.shell_exec.enabled = True
    service.settings.shell_exec.allowlist = ["python3"]
    service.settings.shell_exec.cwd_root = tmp_path

    dry = service.shell_exec(
        ShellExecRequest(argv=["python3", "-c", "print('ok')"], cwd=str(tmp_path), dry_run=True)
    )
    assert dry.dry_run is True

    result = service.shell_exec(
        ShellExecRequest(argv=["python3", "-c", "print('ok')"], cwd=str(tmp_path))
    )
    assert result.exit_code == 0
    assert "ok" in result.stdout

    try:
        service.shell_exec(
            ShellExecRequest(argv=["curl", "https://example.com"], cwd=str(tmp_path))
        )
    except ValueError as exc:
        assert "allowlist" in str(exc) or "denylist" in str(exc)
    else:
        raise AssertionError("Non-allowlisted command should fail")

    timed = service.shell_exec(
        ShellExecRequest(
            argv=["python3", "-c", "import time; time.sleep(2)"],
            cwd=str(tmp_path),
            timeout_s=1,
        )
    )
    assert timed.exit_code == -1


def test_shell_exec_fails_closed_for_write_like_local_command(test_env, tmp_path):
    service = _service(test_env)
    service.settings.shell_exec.enabled = True
    service.settings.shell_exec.allowlist = ["touch"]
    service.settings.shell_exec.denylist = []
    service.settings.shell_exec.cwd_root = tmp_path
    service.settings.shell_exec.isolation_backend = "local"
    service.settings.shell_exec.require_hard_sandbox_for_writes = True
    service.settings.shell_exec.allow_unsafe_local = False

    try:
        service.shell_exec(ShellExecRequest(argv=["touch", "output.txt"], cwd=str(tmp_path)))
    except ValueError as exc:
        assert "requires docker or e2b isolation" in str(exc)
    else:
        raise AssertionError("Write-like local shell_exec command should fail closed")

    service.settings.shell_exec.allow_unsafe_local = True
    result = service.shell_exec(ShellExecRequest(argv=["touch", "output.txt"], cwd=str(tmp_path)))
    assert result.exit_code == 0
    assert (tmp_path / "output.txt").exists()


def test_shell_exec_runs_write_like_command_in_docker_backend(
    test_env,
    tmp_path,
    monkeypatch,
):
    service = _service(test_env)
    service.settings.shell_exec.enabled = True
    service.settings.shell_exec.allowlist = ["touch"]
    service.settings.shell_exec.denylist = []
    service.settings.shell_exec.cwd_root = tmp_path
    service.settings.shell_exec.writable_roots = [tmp_path]
    service.settings.shell_exec.isolation_backend = "docker"
    service.settings.shell_exec.network_mode = "none"

    calls: dict[str, object] = {}

    class _FakeDockerSandbox:
        def run_script(
            self,
            *,
            command: list[str],
            working_dir: Path,
            stdin: str | None = None,
            network_mode: str = "none",
        ) -> SandboxResult:
            _ = stdin
            calls["command"] = command
            calls["working_dir"] = working_dir
            calls["network_mode"] = network_mode
            (working_dir / "output.txt").write_text("", encoding="utf-8")
            return SandboxResult(stdout="created\n", stderr="", exit_code=0, backend="docker")

    monkeypatch.setattr(
        "brain.kernel.tools.local_platform.get_sandbox",
        lambda *args, **kwargs: _FakeDockerSandbox(),
    )

    result = service.shell_exec(
        ShellExecRequest(
            argv=["touch", "output.txt"],
            cwd=str(tmp_path),
            max_file_writes=2,
        )
    )

    assert result.exit_code == 0
    assert result.sandbox_backend == "docker"
    assert result.file_writes == 1
    assert result.stdout == "created\n"
    assert calls == {
        "command": ["touch", "output.txt"],
        "working_dir": tmp_path.resolve(),
        "network_mode": "none",
    }
    assert (tmp_path / "output.txt").exists()


def test_shell_exec_rejects_e2b_backend_for_arbitrary_shell_commands(test_env, tmp_path):
    service = _service(test_env)
    service.settings.shell_exec.enabled = True
    service.settings.shell_exec.allowlist = ["touch"]
    service.settings.shell_exec.denylist = []
    service.settings.shell_exec.cwd_root = tmp_path
    service.settings.shell_exec.writable_roots = [tmp_path]
    service.settings.shell_exec.isolation_backend = "e2b"

    with pytest.raises(ValueError, match="e2b isolation is not supported"):
        service.shell_exec(ShellExecRequest(argv=["touch", "output.txt"], cwd=str(tmp_path)))


def test_web_fetch_extracts_readable_html_and_caches(test_env, tmp_path):
    _ = tmp_path
    service = _service(test_env)

    class _Resp:
        def __init__(self):
            self.headers = Message()
            self.headers["Content-Type"] = "text/html; charset=utf-8"

        def read(self):
            return b"<html><head><title>Demo</title><link rel='canonical' href='https://example.com/canon'></head><body><nav>skip</nav><main><h1>Hello</h1><p>World</p></main></body></html>"

        def geturl(self):
            return "https://example.com/final"

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    with patch("brain.kernel.tools.local_platform.urllib.request.urlopen", return_value=_Resp()):
        first = service.web_fetch(WebFetchRequest(url="https://example.com/start"))
    assert first.title == "Demo"
    assert "Hello" in first.text
    assert first.canonical_url == "https://example.com/canon"

    second = service.web_fetch(WebFetchRequest(url="https://example.com/start"))
    assert second.cache_hit is True


def test_slack_search_email_digest_and_obsidian_canvas_read(test_env, tmp_path):
    service = _service(test_env)

    slack_dir = tmp_path / "slack" / "general"
    slack_dir.mkdir(parents=True)
    (slack_dir / "2026-03-07.json").write_text(
        json.dumps(
            [
                {
                    "user": "U123",
                    "ts": "1710000000.000100",
                    "text": "Decision: ship local-first tooling this week",
                },
                {"user": "U456", "ts": "1710000001.000100", "text": "Random update"},
            ]
        ),
        encoding="utf-8",
    )
    slack = service.slack_message_search(
        SlackMessageSearchRequest(query="local-first tooling", paths=[str(tmp_path / "slack")])
    )
    assert slack["hits"][0]["channel"] == "general"

    mbox_path = tmp_path / "mailbox.mbox"
    box = mailbox.mbox(mbox_path)
    try:
        message = Message()
        message["Subject"] = "Decision follow-up"
        message["From"] = "alice@example.com"
        message["Date"] = "Sat, 07 Mar 2026 10:00:00 +0000"
        message.set_payload(
            "We decided to enable local-first tooling. TODO: write rollout checklist."
        )
        box.add(message)
        box.flush()
    finally:
        box.close()
    digest = service.email_digest(EmailDigestRequest(paths=[str(mbox_path)]))
    assert digest["summary"]["message_count"] == 1
    assert digest["summary"]["task_candidates"] >= 1

    canvas_path = tmp_path / "project.canvas"
    canvas_path.write_text(
        json.dumps(
            {
                "nodes": [
                    {"id": "1", "type": "text", "text": "Ship tooling cleanup", "x": 0, "y": 0},
                    {"id": "2", "type": "file", "file": "notes/plan.md", "x": 10, "y": 10},
                ],
                "edges": [{"id": "e1", "fromNode": "1", "toNode": "2", "label": "supports"}],
            }
        ),
        encoding="utf-8",
    )
    canvas = service.obsidian_canvas_read(ObsidianCanvasReadRequest(paths=[str(canvas_path)]))
    assert canvas["canvases"][0]["linked_files"] == ["notes/plan.md"]


def test_notion_sync_dry_run_and_mocked_push(test_env, tmp_path):
    service = _service(test_env)
    note = get_settings().paths.vault / "notes" / "sync.md"
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("# Sync Note\n\nBody text\n\n- Item one\n", encoding="utf-8")

    dry_run = service.notion_sync(NotionSyncRequest(paths=["notes/sync.md"], dry_run=True))
    assert dry_run["dry_run"] is True
    assert dry_run["synced"][0]["block_count"] >= 2

    service.settings.integrations.notion_enabled = True
    mapping_path = tmp_path / "notion_map.json"
    service.settings.integrations.notion_sync_mapping_path = mapping_path

    from brain.runtime.auth_http import AuthProfile, AuthProfileStore

    AuthProfileStore(service.settings.paths.state_dir / "auth_profiles.json").upsert_profile(
        AuthProfile(
            name="notion",
            base_url="https://api.notion.com",
            headers={"Notion-Version": "2022-06-28"},
            token_env="NOTION_TOKEN",
            provider="notion",
        )
    )

    calls: list[dict[str, str]] = []

    def fake_http_request(**kwargs):
        calls.append({"path_or_url": kwargs["path_or_url"], "method": kwargs.get("method", "GET")})
        if kwargs["path_or_url"] == "/v1/pages":
            return {"status_code": 200, "json": {"id": "page_123"}}
        return {"status_code": 200, "json": {"results": []}}

    with patch("brain.runtime.auth_http.http_request", side_effect=fake_http_request):
        synced = service.notion_sync(
            NotionSyncRequest(paths=["notes/sync.md"], target_parent_id="parent_456")
        )
    assert synced["synced"][0]["page_id"] == "page_123"
    assert mapping_path.exists()
    assert calls[0]["path_or_url"] == "/v1/pages"


def test_task_create_update_and_decision_emit(test_env):
    service = _service(test_env)
    created = service.task_create(TaskCreateRequest(title="Follow up", labels=["meeting"]))
    updated = service.task_update(
        TaskUpdateRequest(task_id=created["task_id"], status="in_progress")
    )
    assert updated["task"]["status"] == "in_progress"

    decision = service.decision_emit(
        DecisionEmitRequest(
            title="Pick local-first tooling",
            summary="Use additive local tools first",
            rationale="Safer migration",
            related_tasks=[created["task_id"]],
        )
    )
    stored = RuntimeDecisionStore(get_settings().paths.db_path).get(decision["record_id"])
    assert stored is not None
    assert stored.output["title"] == "Pick local-first tooling"


def test_memory_search_context_pack_and_eval_run(test_env):
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    class _StubBackend:
        def __init__(self):
            self.mode = "stub"

        def encode(self, texts):
            vectors = []
            for text in texts:
                lowered = text.lower()
                if "alpha" in lowered:
                    vectors.append([1.0, 0.0, 0.0])
                else:
                    vectors.append([0.0, 1.0, 0.0])
            return vectors

    semantic = MemorySemanticIndex(
        settings.paths.chroma_dir / "tooling_upgrade_memory",
        embedding_backend=_StubBackend(),  # type: ignore[arg-type]
    )
    store = MemoryStore(
        settings.paths.db_path, event_log=EventLog(settings.paths.db_path), semantic_index=semantic
    )
    store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="fact",
            content="Alpha roadmap note",
            content_hash=content_hash("Alpha roadmap note"),
        )
    )
    retriever = MemoryRetriever(
        store,
        policy=MemoryPolicy(settings.memory),
        semantic_index=semantic,
        token_budget=200,
        topk_semantic=10,
        topk_fts=10,
    )

    fake_retriever = SimpleNamespace(
        search=lambda intent, top_k=5: [
            SimpleNamespace(
                source_path="vault/alpha.md",
                source_type="vault",
                anchor="vault/alpha.md#alpha",
                content=f"Alpha context for {intent}",
                score=0.9,
            )
        ]
    )
    service = LocalPlatformToolService(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        task_store=AgentTaskStore(settings.paths.db_path),
        runtime_decision_store=RuntimeDecisionStore(settings.paths.db_path),
        memory_store=store,
        memory_retriever=retriever,
        context_pack_service=ContextPackService(
            db_path=settings.paths.db_path,
            state_dir=settings.paths.state_dir,
            vault_path=settings.paths.vault,
            retriever=fake_retriever,
            event_log=EventLog(settings.paths.db_path),
        ),
    )

    memory_hits = service.memory_search_semantic(MemorySearchRequest(query="alpha"))
    assert memory_hits["results"]

    pack = service.context_pack_build(ContextPackBuildRequest(subject="alpha roadmap"))
    assert "facts" in pack
    assert "preferences" in pack
    assert "relevant_memory" in pack
    assert "open_tasks" in pack

    eval_result = service.eval_run(EvalRunRequest(suite="goldens"))
    assert eval_result["suite"] == "goldens"
