"""Structured error behavior in ActionGateway."""

from __future__ import annotations

from dataclasses import dataclass
import json
import sqlite3

from brain.adapters import CapabilityContract
from brain.errors import RuntimeErrorCode
from brain.orchestrator import ActionGateway
from brain.kernel import RunContext
from brain.state import EventLog
from brain.db.topology import StateDatabase, resolve_db_path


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
