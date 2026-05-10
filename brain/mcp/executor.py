"""Policy-mediated MCP capability execution."""

from __future__ import annotations

from time import perf_counter
from typing import Any
from uuid import uuid4

from brain.config import Settings

from .client import MCPClient
from .discovery import MCPDiscoveryService
from .health import MCPHealthMonitor
from .models import (
    CapabilityKind,
    CanonicalCapability,
    ExecutionRequest,
    ExecutionResult,
    PolicyDecision,
)
from .policy import evaluate_execution_policy, name_allowed_for_kind
from .traces import MCPTracer, capability_trace_metadata, preview_payload


class MCPExecutor:
    """Execute normalized MCP capabilities through the approved client layer."""

    def __init__(self, settings: Settings, *, event_log: Any | None = None):
        self.settings = settings
        self.client = MCPClient(settings)
        self.discovery = MCPDiscoveryService(settings)
        self.health = MCPHealthMonitor()
        self.tracer = MCPTracer(event_log)

    def discover(
        self, *, server: str | None = None, refresh: bool = False
    ) -> list[CanonicalCapability]:
        return self.discovery.discover(server=server, refresh=refresh)

    def call_tool(
        self,
        *,
        server: str,
        tool_name: str,
        arguments: dict[str, Any],
        confirm: bool = False,
        session_id: str | None = None,
        trace_id: str | None = None,
    ) -> ExecutionResult:
        request = ExecutionRequest(
            server_id=server,
            capability_name=tool_name,
            kind=CapabilityKind.TOOL,
            arguments=dict(arguments),
            confirm=confirm,
            session_id=session_id,
            trace_id=trace_id or _new_trace_id(),
        )
        capability = self.discovery.find_capability(server=server, name=tool_name, kind="tool")
        return self._execute_tool(request, capability)

    def read_resource(
        self,
        *,
        server: str,
        uri: str,
        confirm: bool = False,
        session_id: str | None = None,
        trace_id: str | None = None,
    ) -> ExecutionResult:
        request = ExecutionRequest(
            server_id=server,
            capability_name=uri,
            kind=CapabilityKind.RESOURCE,
            arguments={"uri": uri},
            confirm=confirm,
            session_id=session_id,
            trace_id=trace_id or _new_trace_id(),
        )
        capability = self.discovery.find_capability(server=server, name=uri, kind="resource")
        return self._execute_read(request, capability)

    def get_prompt(
        self,
        *,
        server: str,
        name: str,
        arguments: dict[str, Any],
        confirm: bool = False,
        session_id: str | None = None,
        trace_id: str | None = None,
    ) -> ExecutionResult:
        request = ExecutionRequest(
            server_id=server,
            capability_name=name,
            kind=CapabilityKind.PROMPT,
            arguments=dict(arguments),
            confirm=confirm,
            session_id=session_id,
            trace_id=trace_id or _new_trace_id(),
        )
        capability = self.discovery.find_capability(server=server, name=name, kind="prompt")
        return self._execute_prompt(request, capability)

    @staticmethod
    def trace_metadata(capability: CanonicalCapability) -> dict[str, Any]:
        return capability_trace_metadata(capability)

    def _build_request_for_explain(
        self, *, server_id: str, capability_name: str, kind: str
    ) -> ExecutionRequest:
        return ExecutionRequest(
            server_id=server_id,
            capability_name=capability_name,
            kind=CapabilityKind(kind),
            arguments={},
            confirm=False,
        )

    def _execute_tool(
        self,
        request: ExecutionRequest,
        capability: CanonicalCapability | None,
    ) -> ExecutionResult:
        server_entry = self.discovery.registry.get(request.server_id)
        if server_entry is None:
            return _missing_server_result(request)
        decision = self._policy_decision(server_entry, capability, request)
        if not decision.allowed:
            return self._blocked_result(request, decision)
        can_execute, health_reason = self.health.can_execute(server_entry)
        if not can_execute:
            return self._blocked_result(
                request,
                PolicyDecision(allowed=False, reason=health_reason, applied_rules=("cooldown",)),
            )

        start = perf_counter()
        retry_count = 0
        result = self.client.call_tool(
            server=request.server_id,
            tool_name=request.capability_name,
            arguments=request.arguments,
        )
        while not result.ok and result.retryable and retry_count < capability.cost.retries:
            retry_count += 1
            result = self.client.call_tool(
                server=request.server_id,
                tool_name=request.capability_name,
                arguments=request.arguments,
            )
        latency_ms = int((perf_counter() - start) * 1000)
        if result.ok:
            self.health.record_success(server_entry, latency_ms=latency_ms)
        else:
            self.health.record_failure(
                server_entry, error=result.error_message or result.error_code or "execution_failed"
            )
        payload = (
            dict(result.output) if isinstance(result.output, dict) else {"value": result.output}
        )
        execution = ExecutionResult(
            success=result.ok,
            server_id=request.server_id,
            capability_name=request.capability_name,
            kind=request.kind,
            output=payload if result.ok else None,
            output_preview=preview_payload(
                payload if result.ok else {"error": result.error_message}
            ),
            latency_ms=latency_ms,
            policy_decision=decision,
            error_code=result.error_code,
            error_message=result.error_message,
            retry_count_used=retry_count,
            trace_id=request.trace_id,
        )
        self.tracer.execution_completed(request, execution)
        return execution

    def _execute_read(
        self,
        request: ExecutionRequest,
        capability: CanonicalCapability | None,
    ) -> ExecutionResult:
        server_entry = self.discovery.registry.get(request.server_id)
        if server_entry is None:
            return _missing_server_result(request)
        decision = self._policy_decision(server_entry, capability, request)
        if not decision.allowed:
            return self._blocked_result(request, decision)
        can_execute, health_reason = self.health.can_execute(server_entry)
        if not can_execute:
            return self._blocked_result(
                request,
                PolicyDecision(allowed=False, reason=health_reason, applied_rules=("cooldown",)),
            )

        start = perf_counter()
        payload = self.client.read_resource(server=request.server_id, uri=request.capability_name)
        latency_ms = int((perf_counter() - start) * 1000)
        ok = "error" not in payload
        if ok:
            self.health.record_success(server_entry, latency_ms=latency_ms)
        else:
            self.health.record_failure(
                server_entry,
                error=str(payload.get("error") or payload.get("error_code") or "execution_failed"),
            )
        execution = ExecutionResult(
            success=ok,
            server_id=request.server_id,
            capability_name=request.capability_name,
            kind=request.kind,
            output=payload if ok else None,
            output_preview=preview_payload(payload),
            latency_ms=latency_ms,
            policy_decision=decision,
            error_code=str(payload.get("error_code")) if not ok else None,
            error_message=str(payload.get("error")) if not ok else None,
            trace_id=request.trace_id,
        )
        self.tracer.execution_completed(request, execution)
        return execution

    def _execute_prompt(
        self,
        request: ExecutionRequest,
        capability: CanonicalCapability | None,
    ) -> ExecutionResult:
        server_entry = self.discovery.registry.get(request.server_id)
        if server_entry is None:
            return _missing_server_result(request)
        decision = self._policy_decision(server_entry, capability, request)
        if not decision.allowed:
            return self._blocked_result(request, decision)
        can_execute, health_reason = self.health.can_execute(server_entry)
        if not can_execute:
            return self._blocked_result(
                request,
                PolicyDecision(allowed=False, reason=health_reason, applied_rules=("cooldown",)),
            )

        start = perf_counter()
        payload = self.client.get_prompt(
            server=request.server_id,
            name=request.capability_name,
            arguments=request.arguments,
        )
        latency_ms = int((perf_counter() - start) * 1000)
        ok = "error" not in payload
        if ok:
            self.health.record_success(server_entry, latency_ms=latency_ms)
        else:
            self.health.record_failure(
                server_entry,
                error=str(payload.get("error") or payload.get("error_code") or "execution_failed"),
            )
        execution = ExecutionResult(
            success=ok,
            server_id=request.server_id,
            capability_name=request.capability_name,
            kind=request.kind,
            output=payload if ok else None,
            output_preview=preview_payload(payload),
            latency_ms=latency_ms,
            policy_decision=decision,
            error_code=str(payload.get("error_code")) if not ok else None,
            error_message=str(payload.get("error")) if not ok else None,
            trace_id=request.trace_id,
        )
        self.tracer.execution_completed(request, execution)
        return execution

    def _blocked_result(
        self, request: ExecutionRequest, decision: PolicyDecision
    ) -> ExecutionResult:
        self.tracer.capability_denied(request, decision)
        return ExecutionResult(
            success=False,
            server_id=request.server_id,
            capability_name=request.capability_name,
            kind=request.kind,
            output_preview=decision.reason,
            policy_decision=decision,
            error_code="MCP_POLICY_BLOCKED",
            error_message=(
                "Confirmation required for MCP capability"
                if decision.requires_confirmation
                else decision.reason
            ),
            trace_id=request.trace_id,
        )

    def _policy_decision(
        self,
        server_entry: Any,
        capability: CanonicalCapability | None,
        request: ExecutionRequest,
    ) -> PolicyDecision:
        if capability is None:
            if not name_allowed_for_kind(
                server_entry,
                name=request.capability_name,
                kind=request.kind.value,
            ):
                return PolicyDecision(
                    allowed=False,
                    reason="capability_not_allowed_by_registry",
                    applied_rules=("allowlist_deny",),
                )
            return PolicyDecision(
                allowed=False,
                reason="capability_not_discovered",
                applied_rules=("discovery_lookup=missing",),
            )
        return evaluate_execution_policy(server_entry, capability, confirm=request.confirm)


def _missing_server_result(request: ExecutionRequest) -> ExecutionResult:
    return ExecutionResult(
        success=False,
        server_id=request.server_id,
        capability_name=request.capability_name,
        kind=request.kind,
        output_preview="unknown server",
        policy_decision=PolicyDecision(allowed=False, reason="unknown_server"),
        error_code="MCP_UNKNOWN_SERVER",
        error_message=f"Unknown MCP server: {request.server_id}",
        trace_id=request.trace_id,
    )


def _new_trace_id() -> str:
    return f"mcp_{uuid4().hex[:12]}"
