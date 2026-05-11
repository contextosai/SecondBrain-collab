"""Bridge that registers n8n workflows as governed ToolSpecs in the kernel ToolRegistry."""

from __future__ import annotations

import logging
import os
import time
from fnmatch import fnmatch
from typing import Any

from brain.config import get_settings
from brain.kernel.contracts import SafetyClass, ToolArgSchema, ToolReturnSchema, ToolSpec
from brain.kernel.tooling.registry import ToolRegistry
from brain.mcp import MCPService
from brain.state.event_log import EventLog

from .client import N8nClient
from .contracts import N8nResult, N8nWorkflowSpec, SideEffectLevel

logger = logging.getLogger(__name__)

_SAFETY_MAP: dict[SideEffectLevel, SafetyClass] = {
    SideEffectLevel.READ_ONLY: SafetyClass.READ_ONLY,
    SideEffectLevel.EXTERNAL_FETCH: SafetyClass.NETWORK,
    SideEffectLevel.SIDE_EFFECTFUL: SafetyClass.DESTRUCTIVE,
    SideEffectLevel.DESTRUCTIVE: SafetyClass.DESTRUCTIVE,
}


def _is_n8n_enabled() -> bool:
    return os.environ.get("SB_N8N_ENABLED", "").lower() in {"1", "true", "yes"}


def _n8n_mcp_server_id() -> str:
    return os.environ.get("SB_N8N_MCP_SERVER_ID", "").strip()


def _has_http_config() -> bool:
    return bool(os.environ.get("SB_N8N_BASE_URL") and os.environ.get("SB_N8N_API_KEY"))


def _safety_for_workflow(spec: N8nWorkflowSpec) -> SafetyClass:
    if spec.requires_approval:
        return SafetyClass.DESTRUCTIVE
    return _SAFETY_MAP.get(spec.side_effect_level, SafetyClass.DESTRUCTIVE)


def starter_workflow_specs() -> list[N8nWorkflowSpec]:
    """Return the built-in starter workflow allowlist."""
    return [
        N8nWorkflowSpec(
            workflow_id="webhook_ping",
            workflow_name="Webhook Ping",
            description="Lightweight n8n health probe that echoes a status payload.",
            webhook_path="/webhook/ping",
            input_schema={
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "Optional probe message."}
                },
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "ok": {"type": "boolean"},
                    "message": {"type": "string"},
                    "timestamp": {"type": "string"},
                },
                "required": ["ok"],
            },
            side_effect_level=SideEffectLevel.READ_ONLY,
            timeout_seconds=10,
            max_retries=1,
            tags=["starter", "healthcheck", "read_only"],
            requires_approval=False,
            http_method="POST",
            mcp_tool_name="webhook_ping",
        ),
        N8nWorkflowSpec(
            workflow_id="send_summary",
            workflow_name="Send Summary",
            description="Send a formatted summary to an external recipient through governed n8n automation.",  # noqa: E501
            webhook_path="/webhook/send-summary",
            input_schema={
                "type": "object",
                "properties": {
                    "recipient": {"type": "string"},
                    "subject": {"type": "string"},
                    "summary": {"type": "string"},
                },
                "required": ["recipient", "summary"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "delivery_status": {"type": "string"},
                    "message_id": {"type": "string"},
                },
            },
            side_effect_level=SideEffectLevel.SIDE_EFFECTFUL,
            timeout_seconds=30,
            max_retries=2,
            tags=["starter", "approval", "notification"],
            requires_approval=True,
            http_method="POST",
            mcp_tool_name="send_summary",
        ),
        N8nWorkflowSpec(
            workflow_id="trigger_ingestion",
            workflow_name="Trigger Ingestion",
            description="Trigger an external ingestion fetch or import job under SecondBrain policy control.",  # noqa: E501
            webhook_path="/webhook/trigger-ingestion",
            input_schema={
                "type": "object",
                "properties": {
                    "source_uri": {"type": "string"},
                    "collection": {"type": "string"},
                    "force": {"type": "boolean"},
                },
                "required": ["source_uri"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "job_id": {"type": "string"},
                    "queued": {"type": "boolean"},
                },
            },
            side_effect_level=SideEffectLevel.SIDE_EFFECTFUL,
            timeout_seconds=30,
            max_retries=2,
            tags=["starter", "approval", "ingestion"],
            requires_approval=True,
            http_method="POST",
            mcp_tool_name="trigger_ingestion",
        ),
    ]


def n8n_inbound_allowed_tools() -> tuple[str, ...]:
    raw = os.environ.get("SB_N8N_INBOUND_ALLOWED_TOOLS", "")
    values = [item.strip() for item in raw.split(",") if item.strip()]
    return tuple(values)


def is_tool_exposed_to_n8n(
    tool_name: str, *, allowed_patterns: tuple[str, ...] | None = None
) -> bool:
    patterns = allowed_patterns if allowed_patterns is not None else n8n_inbound_allowed_tools()
    if not patterns:
        return False
    return any(fnmatch(tool_name, pattern) for pattern in patterns)


def is_tool_exposed_to_n8n_mcp(tool_name: str, *, server_id: str | None = None) -> bool:
    target_server = (server_id or _n8n_mcp_server_id()).strip()
    if not target_server:
        return False
    service = MCPService(get_settings())
    server = service.registry.get(target_server)
    if server is None or not server.allowed_tools:
        return False
    return any(fnmatch(tool_name, pattern) for pattern in server.allowed_tools)


def _resolve_transport(
    *,
    client: N8nClient | None = None,
    mcp_service: MCPService | None = None,
) -> dict[str, Any]:
    mode = "disabled"
    reachable = False
    fallback_reason = ""
    server_id = _n8n_mcp_server_id()

    if not _is_n8n_enabled():
        return {
            "mode": mode,
            "reachable": False,
            "fallback_reason": "",
            "mcp_server_id": server_id,
            "mcp_registered": False,
            "mcp_healthy": False,
            "http_ready": _has_http_config(),
        }

    service = mcp_service or MCPService(get_settings())
    server = service.registry.get(server_id) if server_id else None
    if server is not None:
        mcp_ok, mcp_reason = service.executor.client.probe_server(server=server_id)
        if mcp_ok:
            return {
                "mode": "mcp",
                "reachable": True,
                "fallback_reason": "",
                "mcp_server_id": server_id,
                "mcp_registered": True,
                "mcp_healthy": True,
                "http_ready": _has_http_config(),
            }
        fallback_reason = mcp_reason

    http_ready = _has_http_config()
    if http_ready:
        http_client = client or N8nClient()
        reachable = http_client.health_check()
        mode = "http"
    else:
        mode = "http"
        reachable = False
    return {
        "mode": mode,
        "reachable": reachable,
        "fallback_reason": fallback_reason,
        "mcp_server_id": server_id,
        "mcp_registered": server is not None,
        "mcp_healthy": False,
        "http_ready": http_ready,
    }


def n8n_status_snapshot(
    *,
    client: N8nClient | None = None,
    mcp_service: MCPService | None = None,
) -> dict[str, Any]:
    transport = _resolve_transport(client=client, mcp_service=mcp_service)
    enabled = _is_n8n_enabled()
    inbound_http_allowed = list(n8n_inbound_allowed_tools())
    service = mcp_service or MCPService(get_settings())
    inbound_mcp_allowed: list[str] = []
    server_id = str(transport.get("mcp_server_id") or "")
    if server_id:
        server = service.registry.get(server_id)
        if server is not None:
            inbound_mcp_allowed = list(server.allowed_tools)

    if not enabled:
        message = "n8n integration is disabled. Set SB_N8N_ENABLED=true to enable it."
    elif transport["mode"] == "mcp" and transport["reachable"]:
        message = "n8n MCP endpoint is healthy."
    elif transport["http_ready"] and transport["reachable"]:
        if transport["fallback_reason"]:
            message = f"MCP unavailable, using HTTP fallback: {transport['fallback_reason']}"
        else:
            message = "n8n HTTP API is reachable."
    elif not transport["http_ready"]:
        message = (
            "HTTP fallback is not configured. Set SB_N8N_BASE_URL and SB_N8N_API_KEY, "
            "or configure SB_N8N_MCP_SERVER_ID with a healthy MCP server."
        )
    else:
        message = (
            "n8n is enabled but unreachable. Check SB_N8N_BASE_URL, SB_N8N_API_KEY, "
            "or the MCP server health if SB_N8N_MCP_SERVER_ID is set."
        )

    return {
        "enabled": enabled,
        "base_url": os.environ.get("SB_N8N_BASE_URL", ""),
        "auth_configured": bool(os.environ.get("SB_N8N_API_KEY")),
        "health_reachable": bool(transport["reachable"]),
        "mode": str(transport["mode"]),
        "mcp_server_id": server_id or None,
        "mcp_registered": bool(transport["mcp_registered"]),
        "mcp_healthy": bool(transport["mcp_healthy"]),
        "fallback_reason": str(transport["fallback_reason"] or ""),
        "inbound_http_allowed_tools": inbound_http_allowed,
        "inbound_http_default_deny": len(inbound_http_allowed) == 0,
        "inbound_mcp_allowed_tools": inbound_mcp_allowed,
        "message": message,
    }


class N8nRegistryBridge:
    """Registers n8n workflow specs as governed ToolSpecs."""

    def __init__(
        self,
        registry: ToolRegistry,
        event_log: EventLog | None = None,
        client: N8nClient | None = None,
        mcp_service: MCPService | None = None,
    ) -> None:
        self._registry = registry
        self._event_log = event_log
        self._client = client or N8nClient()
        self._mcp_service = mcp_service
        self._registered: dict[str, N8nWorkflowSpec] = {}

    def register_workflow(self, spec: N8nWorkflowSpec) -> None:
        safety = _safety_for_workflow(spec)
        tool_spec = ToolSpec(
            tool_id=spec.tool_id,
            name=spec.workflow_name,
            description=spec.description,
            safety_class=safety,
            idempotent=(spec.side_effect_level == SideEffectLevel.READ_ONLY),
            args_schema=[
                ToolArgSchema(
                    name="inputs",
                    type="object",
                    required=False,
                    description="JSON inputs forwarded to the n8n workflow.",
                )
            ],
            returns_schema=ToolReturnSchema(
                type="object",
                description="Normalized n8n workflow execution result.",
            ),
            emit_trace=True,
            emit_metric=True,
            max_retries=spec.max_retries,
            timeout_ms=spec.timeout_seconds * 1000,
            metadata={
                "adapter_kind": "n8n",
                "workflow_or_app": spec.workflow_name,
                "workflow_name": spec.workflow_name,
                "workflow_id": spec.workflow_id,
                "side_effect_level": spec.side_effect_level.value,
                "approval_required": spec.requires_approval,
                "timeout_seconds": spec.timeout_seconds,
                "retry_count": spec.max_retries,
                "transport_mode": "mcp_or_http",
                "starter_spec": True,
                "input_schema": spec.input_schema,
                "output_schema": spec.output_schema,
            },
        )

        fn = self._make_callable(spec)

        def check_fn() -> bool:
            transport = _resolve_transport(client=self._client, mcp_service=self._mcp_service)
            return _is_n8n_enabled() and bool(transport["mode"] == "mcp" or transport["http_ready"])

        self._registry.register(tool_spec, fn, check_fn=check_fn)
        self._registered[spec.workflow_id] = spec
        logger.debug("n8n: registered workflow %s as tool %s", spec.workflow_id, spec.tool_id)

    def register_all(self, specs: list[N8nWorkflowSpec] | None = None) -> None:
        for spec in specs or starter_workflow_specs():
            self.register_workflow(spec)

    def list_registered(self) -> list[N8nWorkflowSpec]:
        return list(self._registered.values())

    def _invoke_with_transport(
        self,
        spec: N8nWorkflowSpec,
        inputs: dict[str, Any],
        *,
        session_id: str | None = None,
        trace_id: str | None = None,
    ) -> N8nResult:
        transport = _resolve_transport(client=self._client, mcp_service=self._mcp_service)
        if transport["mode"] == "mcp":
            service = self._mcp_service or MCPService(get_settings())
            payload = service.call_tool(
                server_id=str(transport["mcp_server_id"]),
                capability_name=spec.mcp_tool_name or spec.workflow_id,
                arguments=inputs,
                session_id=session_id,
                trace_id=trace_id,
            )
            if payload.get("success"):
                return N8nResult(
                    workflow_id=spec.workflow_id,
                    success=True,
                    output=dict(payload.get("output") or {}),
                    execution_id=str(payload.get("trace_id") or "") or None,
                    latency_ms=float(payload.get("latency_ms") or 0.0),
                    retries=int(payload.get("retry_count_used") or 0),
                    transport_mode="mcp",
                )
            return N8nResult(
                workflow_id=spec.workflow_id,
                success=False,
                error_message=str(payload.get("error_message") or "n8n MCP call failed"),
                latency_ms=float(payload.get("latency_ms") or 0.0),
                retries=int(payload.get("retry_count_used") or 0),
                transport_mode="mcp",
            )

        result = self._client.invoke_workflow(spec, inputs)
        result.transport_mode = "http"
        return result

    def _make_callable(self, spec: N8nWorkflowSpec):
        event_log = self._event_log

        def _invoke(
            inputs: dict[str, Any] | None = None,
            session_id: str | None = None,
            trace_id: str | None = None,
            **kwargs: Any,
        ) -> dict[str, Any]:
            merged: dict[str, Any] = {**(inputs or {}), **kwargs}
            t0 = time.monotonic()
            result = self._invoke_with_transport(
                spec,
                merged,
                session_id=session_id,
                trace_id=trace_id,
            )
            latency_ms = int((time.monotonic() - t0) * 1000)

            if event_log is not None:
                event_log.log_event(
                    event_type="n8n.workflow.invoked",
                    actor="agent",
                    session_id=session_id,
                    inputs={"workflow_id": spec.workflow_id, "inputs": merged},
                    outputs={
                        "success": result.success,
                        "execution_id": result.execution_id,
                        "error": result.error_message if not result.success else None,
                    },
                    status="completed" if result.success else "failed",
                    latency_ms=latency_ms,
                    trace_id=trace_id,
                    metadata={
                        "tool_name": spec.tool_id,
                        "adapter_kind": "n8n",
                        "workflow_name": spec.workflow_name,
                        "workflow_id": spec.workflow_id,
                        "side_effect_level": spec.side_effect_level.value,
                        "approval_required": spec.requires_approval,
                        "approval_outcome": "prechecked_by_tool_executor",
                        "request_id": trace_id or "",
                        "transport_mode": result.transport_mode,
                        "retry_count": result.retries,
                        "result_status": "success" if result.success else "failed",
                    },
                )

            if not result.success:
                raise RuntimeError(
                    f"n8n workflow {spec.workflow_id!r} failed via {result.transport_mode}: "
                    f"{result.error_message}"
                )
            return result.to_tool_data()

        _invoke.__name__ = f"n8n_{spec.workflow_id}"
        return _invoke
