"""Structured error behavior in ActionGateway."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from brain.adapters import CapabilityContract
from brain.db.topology import StateDatabase, resolve_db_path
from brain.errors import RuntimeErrorCode
from brain.kernel import RunContext
from brain.orchestrator import ActionGateway
from brain.policies import ApprovalMode, canonical_approval_mode, parse_approval_mode
from brain.state import EventLog


@dataclass
class RegistryWithContract:
    capabilities: dict

    def get_contract(self, capability: str) -> CapabilityContract:
        _ = capability
        return CapabilityContract(
            arg_constraints={"query": {"type": "string", "required": True}},
        )

    def is_read_only(self, capability: str) -> bool:
        _ = capability
        return True

    def execute(self, capability: str, args: dict) -> dict:
        _ = capability
        _ = args
        return {"ok": True}


@dataclass
class RegistryWithAdapterError:
    capabilities: dict

    def get_contract(self, capability: str) -> CapabilityContract:
        _ = capability
        return CapabilityContract(arg_constraints={})

    def is_read_only(self, capability: str) -> bool:
        _ = capability
        return True

    def execute(self, capability: str, args: dict) -> dict:
        _ = capability
        _ = args
        return {"error": "upstream exploded"}


@dataclass
class RegistryWithContractResult:
    capabilities: dict

    def get_contract(self, capability: str) -> CapabilityContract:
        _ = capability
        return CapabilityContract(arg_constraints={})

    def is_read_only(self, capability: str) -> bool:
        _ = capability
        return False

    def execute(self, capability: str, args: dict) -> dict:
        _ = capability
        _ = args
        return {
            "status": "ok",
            "artifacts": ["/tmp/out.md"],
            "citations": [{"type": "local", "path": "vault/note.md"}],
            "mutations": ["filesystem_write"],
        }


@dataclass
class RegistryWithApprovalContracts:
    capabilities: dict
    calls: int = 0

    def get_contract(self, capability: str) -> CapabilityContract:
        read_only = self.is_read_only(capability)
        return CapabilityContract(
            approval_mode="read_only" if read_only else "local_write",
            arg_constraints={},
            idempotency_required=not read_only,
        )

    def is_read_only(self, capability: str) -> bool:
        return capability == "vault_search"

    def execute(self, capability: str, args: dict) -> dict:
        self.calls += 1
        if self.is_read_only(capability):
            return {"status": "ok", "results": [{"text": "matched"}]}
        return {"status": "ok", "mutations": ["index_write"], "path": str(args.get("path", ""))}


def _latest_gateway_event(runtime_db_path, capability: str) -> tuple[dict, dict, dict]:
    with sqlite3.connect(runtime_db_path) as conn:
        row = conn.execute(
            """
            SELECT inputs_json, outputs_json, metadata_json
            FROM events
            WHERE event_type = 'action_gateway.invoke'
              AND inputs_json LIKE ?
            ORDER BY ts DESC
            LIMIT 1
            """,
            (f'%"capability": "{capability}"%',),
        ).fetchone()
    assert row is not None
    return (
        json.loads(str(row[0] or "{}")),
        json.loads(str(row[1] or "{}")),
        json.loads(str(row[2] or "{}")),
    )


def test_approval_mode_accepts_contextos_tiers_and_preserves_legacy_aliases():
    assert parse_approval_mode("local_write") == ApprovalMode.LOCAL_WRITE
    assert parse_approval_mode("network") == ApprovalMode.NETWORK
    assert parse_approval_mode("delegated") == ApprovalMode.DELEGATED
    assert parse_approval_mode("destructive") == ApprovalMode.DESTRUCTIVE
    assert parse_approval_mode("safe") == ApprovalMode.SAFE
    assert canonical_approval_mode("safe") == ApprovalMode.LOCAL_WRITE
    assert canonical_approval_mode("full") == ApprovalMode.DESTRUCTIVE


def test_action_gateway_returns_arg_schema_violation(test_env):
    event_log = EventLog(test_env["state"] / "events.db")
    registry = RegistryWithContract(capabilities={"vault_search": object()})
    gateway = ActionGateway(
        registry=registry,
        event_log=event_log,
        allowlist={"vault_search"},
    )

    result = gateway.invoke("vault_search", {"top_k": 5}, session_id="sess_contract")
    assert result["error_code"] == RuntimeErrorCode.ARG_SCHEMA_VIOLATION
    assert result["retryable"] is True
    assert "required" in result["error"].lower()


def test_action_gateway_wraps_adapter_raw_error(test_env):
    event_log = EventLog(test_env["state"] / "events.db")
    registry = RegistryWithAdapterError(capabilities={"vault_search": object()})
    gateway = ActionGateway(
        registry=registry,
        event_log=event_log,
        allowlist={"vault_search"},
    )

    result = gateway.invoke("vault_search", {"query": "hello"}, session_id="sess_adapter_err")
    assert result["error_code"] == RuntimeErrorCode.ADAPTER_ERROR
    assert result["retryable"] is False


def test_action_gateway_unknown_tool_has_canonical_code(test_env):
    event_log = EventLog(test_env["state"] / "events.db")
    registry = RegistryWithContract(capabilities={"vault_search": object()})
    gateway = ActionGateway(
        registry=registry,
        event_log=event_log,
        allowlist={"missing_capability"},
    )

    result = gateway.invoke("missing_capability", {"query": "hello"}, session_id="sess_missing")
    assert result["error_code"] == RuntimeErrorCode.TOOL_NOT_FOUND
    assert result["retryable"] is False


def test_action_gateway_invoke_with_context_preserves_trace_and_contract_fields(test_env):
    db_path = test_env["state"] / "events.db"
    runtime_db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
    event_log = EventLog(test_env["state"] / "events.db")
    registry = RegistryWithContractResult(capabilities={"ingest": object()})
    gateway = ActionGateway(
        registry=registry,
        event_log=event_log,
        allowlist={"ingest"},
    )

    result = gateway.invoke_with_context(
        "ingest",
        {"path": "vault"},
        run_context=RunContext(
            session_id="sess_contract_trace",
            actor="agent",
            permission_mode="ask",
            trace_id="trace_contract_1",
        ),
        confirm_write=True,
    )
    assert result.status == "ok"
    assert result.error is None
    assert result.telemetry.get("trace_id") == "trace_contract_1"
    assert "/tmp/out.md" in result.artifacts
    assert result.citations
    assert "write" in result.risk_tags
    assert "filesystem_write" in result.mutations

    with sqlite3.connect(runtime_db_path) as conn:
        row = conn.execute(
            """
            SELECT trace_id, metadata_json
            FROM events
            WHERE event_type = 'action_gateway.invoke'
            ORDER BY ts DESC
            LIMIT 1
            """
        ).fetchone()
    assert row is not None
    assert str(row[0]) == "trace_contract_1"
    metadata = json.loads(str(row[1] or "{}"))
    assert metadata.get("permission_mode") == "ask"


def test_action_gateway_logs_contextos_tool_envelopes_for_read_and_local_write(test_env):
    db_path = test_env["state"] / "events.db"
    runtime_db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
    event_log = EventLog(db_path)
    registry = RegistryWithApprovalContracts(
        capabilities={"vault_search": object(), "ingest": object()},
    )
    gateway = ActionGateway(
        registry=registry,
        event_log=event_log,
        allowlist={"vault_search", "ingest"},
    )

    read_result = gateway.invoke_with_context(
        "vault_search",
        {"query": "contextos", "evidence_refs": ["ev_1"]},
        run_context=RunContext(
            run_id="run_contextos_read",
            session_id="sess_contextos",
            actor="agent",
            permission_mode="ask",
            trace_id="trace_contextos_read",
            metadata={"approval_mode": "local_write"},
        ),
    )

    assert read_result.status == "ok"
    read_inputs, read_outputs, read_metadata = _latest_gateway_event(
        runtime_db_path,
        "vault_search",
    )
    read_call = read_inputs["tool_call"]
    read_envelope = read_outputs["tool_result"]
    assert read_call["envelope_version"] == "contextos.tool_call.v1"
    assert read_call["run_id"] == "run_contextos_read"
    assert read_call["trace_id"] == "trace_contextos_read"
    assert read_call["capability_id"] == "vault_search"
    assert read_call["approval_mode_requested"] == "local_write"
    assert read_call["approval_mode_effective"] == "read_only"
    assert read_call["approval_mode_highest"] == "read_only"
    assert read_call["policy_decision_id"].startswith("pol_")
    assert read_call["evidence_refs"] == ["ev_1"]
    assert read_call["idempotency_key"] is None
    assert read_envelope["envelope_version"] == "contextos.tool_result.v1"
    assert read_envelope["tool_call_id"] == read_call["tool_call_id"]
    assert read_envelope["policy_decision_id"] == read_call["policy_decision_id"]
    assert read_metadata["policy_decision_id"] == read_call["policy_decision_id"]
    assert read_metadata["policy_decision"]["allowed"] is True

    write_result = gateway.invoke_with_context(
        "ingest",
        {"path": "vault/note.md"},
        run_context=RunContext(
            run_id="run_contextos_write",
            session_id="sess_contextos",
            actor="agent",
            permission_mode="ask",
            trace_id="trace_contextos_write",
            metadata={"approval_mode": "local_write"},
        ),
        confirm_write=True,
    )

    assert write_result.status == "ok"
    assert "write" in write_result.risk_tags
    write_inputs, write_outputs, write_metadata = _latest_gateway_event(
        runtime_db_path,
        "ingest",
    )
    write_call = write_inputs["tool_call"]
    write_envelope = write_outputs["tool_result"]
    assert write_call["run_id"] == "run_contextos_write"
    assert write_call["trace_id"] == "trace_contextos_write"
    assert write_call["approval_mode_requested"] == "local_write"
    assert write_call["approval_mode_effective"] == "local_write"
    assert write_call["approval_mode_highest"] == "local_write"
    assert write_call["idempotency_key"].startswith("idem_")
    assert write_call["policy_decision_id"].startswith("pol_")
    assert write_envelope["tool_call_id"] == write_call["tool_call_id"]
    assert write_envelope["mutations"] == ["index_write"]
    assert write_envelope["risk_tags"] == ["write"]
    assert write_metadata["approval_mode_effective"] == "local_write"
