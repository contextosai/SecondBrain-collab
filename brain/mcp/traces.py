"""Trace/event helpers for MCP discovery and execution."""

from __future__ import annotations

import json
from typing import Any

from .models import (
    ApprovalMemoryRecord,
    ApprovalRequest,
    ApprovalResolution,
    CanonicalCapability,
    CapabilityExposureResult,
    CapabilityQualityScore,
    CompiledContextArtifact,
    DiscoveryResult,
    ExecutionRequest,
    ExecutionResult,
    GovernanceDecisionRecord,
    McpEvalRun,
    PolicyDecision,
    ServerReputationScore,
)

_SENSITIVE_KEYS = {
    "authorization",
    "cookie",
    "password",
    "secret",
    "token",
    "api_key",
    "access_token",
    "refresh_token",
}


def capability_trace_metadata(capability: CanonicalCapability) -> dict[str, Any]:
    return {
        "mcp_provider": capability.provider,
        "mcp_server_id": capability.server_id,
        "mcp_kind": capability.kind.value,
        "mcp_capability": capability.name,
        "mcp_tags": list(capability.tags),
    }


def redact_payload(payload: Any) -> Any:
    if isinstance(payload, dict):
        redacted: dict[str, Any] = {}
        for key, value in payload.items():
            if str(key).lower() in _SENSITIVE_KEYS:
                redacted[str(key)] = "[REDACTED]"
            else:
                redacted[str(key)] = redact_payload(value)
        return redacted
    if isinstance(payload, list):
        return [redact_payload(item) for item in payload]
    return payload


def preview_payload(payload: Any, *, limit: int = 240) -> str:
    rendered = json.dumps(redact_payload(payload), ensure_ascii=True, sort_keys=True)
    return rendered if len(rendered) <= limit else f"{rendered[: limit - 3]}..."


class MCPTracer:
    """Adapter over EventLog for MCP-specific structured events."""

    def __init__(self, event_log: Any | None):
        self.event_log = event_log

    def discovery_completed(self, result: DiscoveryResult, *, trace_id: str | None = None) -> None:
        if self.event_log is None:
            return
        outputs = {
            "server_id": result.server_id,
            "capability_count": len(result.capabilities),
            "errors": list(result.errors),
            "cached": result.cached,
        }
        self.event_log.log_event(
            event_type="mcp.discovery.completed",
            actor="system",
            session_id=result.server_id,
            outputs=outputs,
            status="completed" if not result.errors else "partial",
            trace_id=trace_id,
            metadata={"server_id": result.server_id},
        )

    def exposure_selected(
        self, exposure: CapabilityExposureResult, *, session_id: str | None = None
    ) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type="mcp.exposure.computed",
            actor="system",
            session_id=session_id,
            outputs={
                "intent": exposure.intent,
                "agent_profile": exposure.agent_profile,
                "selected_count": len(exposure.selected),
                "selected": [item.qualified_name for item in exposure.selected],
                "excluded_count": len(exposure.excluded),
                "excluded": [dict(item) for item in exposure.excluded[:20]],
            },
            status="completed",
            metadata={
                "intent": exposure.intent,
                "agent_profile": exposure.agent_profile,
            },
        )

    def capability_denied(
        self,
        request: ExecutionRequest,
        decision: PolicyDecision,
    ) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type="mcp.capability.denied",
            actor="system",
            session_id=request.session_id or request.server_id,
            inputs={
                "server_id": request.server_id,
                "capability_name": request.capability_name,
                "kind": request.kind.value,
                "arguments": redact_payload(request.arguments),
            },
            outputs={"policy_decision": decision.to_dict()},
            status="blocked",
            trace_id=request.trace_id,
            metadata={
                "server_id": request.server_id,
                "capability_name": request.capability_name,
                "kind": request.kind.value,
            },
        )

    def execution_completed(self, request: ExecutionRequest, result: ExecutionResult) -> None:
        if self.event_log is None:
            return
        event_type = {
            "tool": "mcp.tool.called",
            "resource": "mcp.resource.read",
            "prompt": "mcp.prompt.fetched",
        }[request.kind.value]
        self.event_log.log_event(
            event_type=event_type,
            actor="system",
            session_id=request.session_id or request.server_id,
            inputs={
                "server_id": request.server_id,
                "capability_name": request.capability_name,
                "kind": request.kind.value,
                "arguments": redact_payload(request.arguments),
            },
            outputs={
                "success": result.success,
                "output_preview": result.output_preview,
                "error_code": result.error_code,
                "error_message": result.error_message,
                "retry_count_used": result.retry_count_used,
            },
            status="completed" if result.success else "failed",
            latency_ms=result.latency_ms,
            trace_id=result.trace_id,
            metadata={
                "server_id": request.server_id,
                "capability_name": request.capability_name,
                "kind": request.kind.value,
                "policy_decision": result.policy_decision.to_dict(),
            },
        )
        if request.kind.value == "tool":
            self.event_log.log_tool_call(
                session_id=request.session_id or request.server_id,
                tool_name=f"mcp:{request.server_id}:{request.capability_name}",
                tool_args_json=json.dumps(
                    redact_payload(request.arguments), ensure_ascii=True, sort_keys=True
                ),
                tool_result_json=json.dumps(
                    {
                        "success": result.success,
                        "output_preview": result.output_preview,
                        "error_code": result.error_code,
                        "error_message": result.error_message,
                    },
                    ensure_ascii=True,
                    sort_keys=True,
                ),
                status="completed" if result.success else "failed",
                latency_ms=result.latency_ms,
                trace_id=result.trace_id,
                metadata={
                    "server_id": request.server_id,
                    "capability_name": request.capability_name,
                    "kind": request.kind.value,
                    "policy_decision": result.policy_decision.to_dict(),
                },
            )

    def approval_requested(self, request: ApprovalRequest) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type="mcp.approval.requested",
            actor="system",
            session_id=request.session_id,
            inputs=redact_payload(request.to_dict()),
            status="pending",
            trace_id=request.trace_id,
            metadata={
                "server_id": request.server_id,
                "capability_name": request.capability_name,
                "kind": request.kind.value,
            },
        )

    def approval_resolved(self, request: ApprovalRequest, resolution: ApprovalResolution) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type="mcp.approval.resolved",
            actor="user",
            session_id=request.session_id,
            inputs=redact_payload(request.to_dict()),
            outputs=resolution.to_dict(),
            status="completed" if resolution.approved else "blocked",
            trace_id=request.trace_id,
            metadata={
                "server_id": request.server_id,
                "capability_name": request.capability_name,
                "kind": request.kind.value,
            },
        )

    def approval_remembered(self, record: ApprovalMemoryRecord) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type="mcp.approval.remembered",
            actor="user",
            session_id=record.session_id or record.server_id,
            outputs=record.to_dict(),
            status="completed",
            metadata={
                "server_id": record.server_id,
                "capability_name": record.capability_name,
                "scope": record.scope.value,
            },
        )

    def approval_reused(
        self,
        request: ApprovalRequest,
        resolution: ApprovalResolution,
        *,
        memory_id: str | None = None,
    ) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type="mcp.approval.reused",
            actor="system",
            session_id=request.session_id,
            inputs=redact_payload(request.to_dict()),
            outputs={
                **resolution.to_dict(),
                "memory_id": memory_id,
            },
            status="completed" if resolution.approved else "blocked",
            trace_id=request.trace_id,
            metadata={
                "server_id": request.server_id,
                "capability_name": request.capability_name,
                "kind": request.kind.value,
            },
        )

    def approval_revoked(
        self, record_id: str, *, server_id: str = "", capability_name: str = "", reason: str = ""
    ) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type="mcp.approval.revoked",
            actor="user",
            session_id=server_id or "mcp",
            outputs={
                "memory_id": record_id,
                "reason": reason,
            },
            status="completed",
            metadata={
                "server_id": server_id,
                "capability_name": capability_name,
            },
        )

    def capability_score_updated(self, score: CapabilityQualityScore) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type="mcp.capability.score.updated",
            actor="system",
            session_id=score.server_id,
            outputs=score.to_dict(),
            status="completed",
            metadata={
                "server_id": score.server_id,
                "capability_name": score.capability_name,
            },
        )

    def server_reputation_changed(self, score: ServerReputationScore) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type="mcp.server.reputation.changed",
            actor="system",
            session_id=score.server_id,
            outputs=score.to_dict(),
            status="completed",
            metadata={"server_id": score.server_id},
        )

    def governance_decision(self, decision: GovernanceDecisionRecord) -> None:
        if self.event_log is None:
            return
        event_type = {
            "quarantine": "mcp.server.quarantined",
            "unquarantine": "mcp.server.unquarantined",
        }.get(decision.action, "mcp.governance.recorded")
        self.event_log.log_event(
            event_type=event_type,
            actor="operator",
            session_id=decision.target_id,
            outputs=decision.to_dict(),
            status="completed",
            metadata={
                "target_id": decision.target_id,
                "action": decision.action,
            },
        )

    def eval_started(self, *, eval_run_id: str, suite: str) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type="mcp.eval.started",
            actor="system",
            session_id=eval_run_id,
            outputs={"eval_run_id": eval_run_id, "suite": suite},
            status="pending",
        )

    def eval_completed(self, run: McpEvalRun) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type="mcp.eval.completed",
            actor="system",
            session_id=run.eval_run_id,
            outputs=run.to_dict(),
            status=str(run.summary.get("status", "completed")),
            metadata={"suite": run.suite},
        )

    def resource_compiled(
        self, artifact: CompiledContextArtifact, *, session_id: str | None = None
    ) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type="mcp.resource.compiled",
            actor="system",
            session_id=session_id or artifact.server_id,
            outputs={
                "server_id": artifact.server_id,
                "resource_uri": artifact.resource_uri,
                "stored_path": artifact.stored_path,
                "content_hash": artifact.content_hash,
                "refresh_policy": artifact.refresh_policy,
            },
            status="completed",
            metadata={
                "source_type": artifact.source_type,
                "server_id": artifact.server_id,
                "resource_uri": artifact.resource_uri,
            },
        )
