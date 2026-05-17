"""Dedicated inbound surface for governed n8n tool access."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from brain.agent_identity import identity_audit_log_kwargs, mint_run_identity_from_key_store
from brain.integrations.n8n.registry_bridge import (
    is_tool_exposed_to_n8n,
    n8n_inbound_allowed_tools,
)
from brain.kernel import (
    RunContext,
    ToolExecutor,
    ToolPolicy,
    get_default_registry,
    required_identity_scopes_for_tool,
)
from brain.kernel.hook_registry import HookRegistry
from brain.kernel.hooks import AuditLogHook, MemoryWriteValidationHook, SecretScanHook

from ..auth import require_auth
from ..models import N8nToolInvokeRequest
from ..payloads import approval_payload_for_n8n_tool
from ..services import ServeServices


def _approved_destructive_hook_registry() -> HookRegistry:
    registry = HookRegistry(install_defaults=False)
    audit = AuditLogHook()
    registry.register("*", audit, kind="pre")
    registry.register("*", audit, kind="post")
    registry.register("*", SecretScanHook(), kind="pre")
    registry.register("*.memory*", MemoryWriteValidationHook(), kind="pre")
    registry.register("memory*", MemoryWriteValidationHook(), kind="pre")
    return registry


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    @router.get("/integrations/n8n/tools")
    def list_tools(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        registry = get_default_registry()
        patterns = n8n_inbound_allowed_tools()
        rows = []
        for spec in registry.list_all(available_only=True):
            if not is_tool_exposed_to_n8n(spec.tool_id, allowed_patterns=patterns):
                continue
            rows.append(
                {
                    "tool_id": spec.tool_id,
                    "name": spec.name,
                    "description": spec.description,
                    "safety_class": spec.safety_class.value,
                    "metadata": spec.metadata,
                }
            )
        return {
            "default_deny": not bool(patterns),
            "allowed_patterns": list(patterns),
            "tools": rows,
        }

    @router.post("/integrations/n8n/tools/{tool_id}/invoke")
    def invoke_tool(tool_id: str, run: N8nToolInvokeRequest, request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)

        if not is_tool_exposed_to_n8n(tool_id):
            services.event_log.log_event(
                event_type="n8n.inbound.tool_call",
                actor="n8n",
                session_id=run.session_id,
                inputs={"tool_id": tool_id, "args": run.args},
                outputs={"error": "Tool is not allowlisted for n8n inbound exposure."},
                status="denied",
                metadata={
                    "adapter_kind": "n8n_inbound",
                    "tool_name": tool_id,
                    "approval_required": False,
                    "approval_outcome": "not_evaluated",
                    "result_status": "denied",
                },
            )
            raise HTTPException(
                status_code=403,
                detail=(
                    "Tool is not allowlisted for n8n inbound exposure. "
                    "Set SB_N8N_INBOUND_ALLOWED_TOOLS explicitly to expose it."
                ),
            )

        registry = get_default_registry()
        spec = registry.get(tool_id)
        if spec is None:
            raise HTTPException(status_code=404, detail=f"Unknown tool: {tool_id}")
        if not registry.is_available(tool_id):
            raise HTTPException(
                status_code=503,
                detail=f"Tool {tool_id} is registered but currently unavailable.",
            )

        approval_required = (
            services.enforce_approvals and spec.safety_class != spec.safety_class.READ_ONLY
        )
        approval_payload = approval_payload_for_n8n_tool(tool_id, run.args)
        approved_tools: set[str] | None = None
        approval_outcome = (
            "not_required"
            if spec.safety_class == spec.safety_class.READ_ONLY
            else "disabled"
            if not services.enforce_approvals
            else "not_evaluated"
        )

        ctx = RunContext.create(
            agent_name="serve.n8n",
            intent=f"n8n inbound invoke {tool_id}",
            user_sid=run.person_id,
            session_id=run.session_id,
            metadata={
                "source": "sb.serve.n8n",
                "tool_id": tool_id,
                "approval_required": approval_required,
                "approval_request_id": run.approval_request_id or "",
            },
        )
        mint_run_identity_from_key_store(
            ctx,
            services.settings.paths.state_dir,
            scopes=required_identity_scopes_for_tool(spec),
        )

        if approval_required and not run.approval_request_id:
            request_id = services.approval_policy.create_approval_request(
                session_id=run.session_id,
                agent_id="serve.n8n",
                tool_name=tool_id,
                person_id=run.person_id,
                payload=approval_payload,
            )
            audit = identity_audit_log_kwargs(
                ctx,
                actor="n8n",
                metadata={
                    "adapter_kind": "n8n_inbound",
                    "tool_name": tool_id,
                    "approval_required": True,
                    "approval_outcome": "required",
                    "result_status": "approval_required",
                },
            )
            services.event_log.log_event(
                event_type="n8n.inbound.tool_call",
                inputs={"tool_id": tool_id, "args": run.args},
                outputs={"approval_request_id": request_id},
                status="approval_required",
                **audit,
            )
            raise HTTPException(
                status_code=409,
                detail={
                    "status": "approval_required",
                    "approval_request_id": request_id,
                    "tool_id": tool_id,
                    "reason": approval_payload["reason"],
                },
            )

        if run.approval_request_id:
            request_row = services.approval_policy.get_request(run.approval_request_id)
            if request_row is None:
                raise HTTPException(status_code=404, detail="Approval request not found.")
            if str(request_row.get("status", "")) != "approved":
                raise HTTPException(status_code=409, detail="Approval request is not approved.")
            request_payload = request_row.get("payload", {})
            if str(request_payload.get("pattern", "")) != str(approval_payload.get("pattern", "")):
                raise HTTPException(
                    status_code=409,
                    detail="Approval request does not match the requested n8n tool call.",
                )
            if str(request_row.get("agent_id") or "") != "serve.n8n":
                raise HTTPException(
                    status_code=409,
                    detail="Approval request does not belong to n8n inbound tools.",
                )
            if str(request_row.get("tool_name") or "") != tool_id:
                raise HTTPException(
                    status_code=409,
                    detail="Approval request does not match the requested n8n tool.",
                )
            if str(request_row.get("session_id") or "") != run.session_id:
                raise HTTPException(
                    status_code=409,
                    detail="Approval request does not match the requested n8n session.",
                )
            approved_tools = {tool_id}
            approval_outcome = "approved"

        if not services.enforce_approvals and spec.safety_class == spec.safety_class.DESTRUCTIVE:
            approved_tools = {tool_id}

        executor_kwargs: dict[str, Any] = {}
        if approved_tools is not None and spec.safety_class == spec.safety_class.DESTRUCTIVE:
            executor_kwargs["hook_registry"] = _approved_destructive_hook_registry()
        executor = ToolExecutor(
            registry,
            ToolPolicy.normal(
                allowed_tools={tool_id},
                approved_tools=approved_tools,
                identity_required=True,
            ),
            event_log=services.event_log,
            **executor_kwargs,
        )
        result = executor.execute(ctx, tool_id, run.args)

        audit = identity_audit_log_kwargs(
            ctx,
            actor="n8n",
            metadata={
                "adapter_kind": "n8n_inbound",
                "tool_name": tool_id,
                "approval_required": approval_required,
                "approval_outcome": approval_outcome,
                "result_status": "success" if result.success else "failed",
                "error_code": result.error_code.value if result.error_code else None,
            },
        )
        services.event_log.log_event(
            event_type="n8n.inbound.tool_call",
            inputs={"tool_id": tool_id, "args": run.args},
            outputs=result.data if result.success else {"error": result.error_message},
            status="completed" if result.success else "failed",
            latency_ms=int(result.latency_ms),
            **audit,
        )

        if not result.success:
            raise HTTPException(status_code=400, detail=result.error_message)

        return {
            "tool_id": tool_id,
            "success": True,
            "trace_id": ctx.trace_id,
            "latency_ms": result.latency_ms,
            "data": result.data,
        }

    return router
