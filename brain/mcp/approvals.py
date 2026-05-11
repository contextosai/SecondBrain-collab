"""Human approval workflow helpers for side-effecting MCP actions."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

from rich.console import Console
from rich.panel import Panel

from brain.interactive_prompt import prompt_text
from brain.orchestrator.approvals import ApprovalStore

from .approval_memory import MCPApprovalMemoryStore
from .models import (
    ApprovalConstraint,
    ApprovalDecision,
    ApprovalRequest,
    ApprovalResolution,
    ApprovalScope,
    ApprovalSource,
    CapabilityKind,
)
from .traces import preview_payload

if TYPE_CHECKING:
    from .service import MCPService


class MCPApprovalManager:
    """Resolve once/session-scoped MCP approvals for chat/runtime usage."""

    def __init__(
        self,
        *,
        service: MCPService,
        approval_store: ApprovalStore,
        memory_store: MCPApprovalMemoryStore | None = None,
    ):
        self.service = service
        self.approval_store = approval_store
        self.memory_store = memory_store or MCPApprovalMemoryStore(service.settings.paths.db_path)

    def build_request(
        self,
        *,
        session_id: str,
        server_id: str,
        capability_name: str,
        arguments: dict[str, Any],
        profile: str = "default",
        trace_id: str | None = None,
    ) -> ApprovalRequest:
        explain = self.service.explain(
            server_id=server_id,
            capability_name=capability_name,
            kind="tool",
            intent="",
            agent_profile="default",
        )
        policy = explain.get("policy") or {}
        server = self.service.registry.get(server_id)
        safety = explain.get("safety", {})
        argument_preview = preview_payload(arguments)
        side_effect_class = (
            "destructive"
            if explain.get("safety", {}).get("destructive")
            else (
                "external_write"
                if explain.get("safety", {}).get("external_side_effects")
                else "write"
            )
        )
        return ApprovalRequest(
            session_id=session_id,
            server_id=server_id,
            capability_name=capability_name,
            kind=CapabilityKind.TOOL,
            reason=str(policy.get("reason") or "confirmation_required"),
            argument_preview=argument_preview,
            side_effect_class=side_effect_class,
            transport=str(server.transport if server is not None else ""),
            trust_tier=str(server.trust_tier if server is not None else ""),
            profile=profile,
            workspace_id=str(self.service.settings.paths.vault),
            safety_fingerprint=_fingerprint(
                {
                    "server_id": server_id,
                    "capability_name": capability_name,
                    "transport": str(server.transport if server is not None else ""),
                    "trust_tier": str(server.trust_tier if server is not None else ""),
                    "safety": safety,
                }
            ),
            chosen_for=str(explain.get("description") or ""),
            trace_id=trace_id,
        )

    def resolve(self, request: ApprovalRequest) -> ApprovalResolution | None:
        constraint = self._constraint(request)
        durable = self.memory_store.match(request=request, constraint=constraint)
        if durable is not None:
            resolution = ApprovalResolution(
                approved=durable.decision == "allow",
                scope=durable.scope,
                cached=True,
                approval_id=durable.memory_id,
                reason=f"remembered_{durable.decision}:{durable.scope.value}",
            )
            self.service.tracer.approval_reused(request, resolution, memory_id=durable.memory_id)
            return resolution
        for gate_id, scope in self._deny_gates(request):
            rows = self.approval_store.list_subject(request.session_id)
            for row in rows:
                if row.get("gate_id") == gate_id and str(row.get("decision")).lower() == "denied":
                    return ApprovalResolution(
                        approved=False,
                        scope=scope,
                        cached=True,
                        approval_id=str(row.get("approval_id") or ""),
                        reason=f"cached_denial:{gate_id}",
                    )
        for gate_id, scope in self._allow_gates(request):
            if self.approval_store.is_approved(request.session_id, gate_id):
                return ApprovalResolution(
                    approved=True,
                    scope=scope,
                    cached=True,
                    reason=f"cached_approval:{gate_id}",
                )
        return None

    def prompt_and_record(self, console: Console, request: ApprovalRequest) -> ApprovalResolution:
        cached = self.resolve(request)
        if cached is not None:
            style = "green" if cached.approved else "red"
            console.print(f"[{style}]MCP approval memory:[/{style}] {cached.reason}")
            return cached
        self.service.tracer.approval_requested(request)
        console.print(
            Panel.fit(
                "\n".join(
                    [
                        f"[bold]Server:[/bold] {request.server_id}",
                        f"[bold]Capability:[/bold] {request.capability_name}",
                        f"[bold]Why:[/bold] {request.reason}",
                        f"[bold]Side effects:[/bold] {request.side_effect_class}",
                        f"[bold]Arguments:[/bold] {request.argument_preview}",
                    ]
                ),
                title="MCP Approval Required",
                border_style="yellow",
            )
        )
        choice = prompt_text(
            console=console,
            prompt="Approve? y=once m=session c=capability s=server p=profile n=deny x=deny-capability",  # noqa: E501
            required=True,
            history_name="mcp_approval",
            validator=lambda value: (
                None
                if value.lower() in {"y", "m", "c", "s", "p", "n", "x"}
                else "Enter y, m, c, s, p, n, or x."
            ),
        ).lower()
        if choice == "y":
            resolution = ApprovalResolution(
                approved=True, scope=ApprovalScope.ONCE, reason="approved_once"
            )
        elif choice == "m":
            approval_id = self._record_session(
                request, ApprovalDecision(approved=True, scope=ApprovalScope.SESSION)
            )
            resolution = ApprovalResolution(
                approved=True,
                scope=ApprovalScope.SESSION,
                approval_id=approval_id,
                reason="approved_session",
            )
        elif choice == "c":
            record = self._remember(
                request,
                ApprovalResolution(
                    approved=True, scope=ApprovalScope.CAPABILITY, reason="approved_capability"
                ),
            )
            resolution = ApprovalResolution(
                approved=True,
                scope=ApprovalScope.CAPABILITY,
                approval_id=record.memory_id,
                reason="approved_capability",
            )
        elif choice == "s":
            record = self._remember(
                request,
                ApprovalResolution(
                    approved=True, scope=ApprovalScope.SERVER, reason="approved_server"
                ),
            )
            resolution = ApprovalResolution(
                approved=True,
                scope=ApprovalScope.SERVER,
                approval_id=record.memory_id,
                reason="approved_server",
            )
        elif choice == "p":
            record = self._remember(
                request,
                ApprovalResolution(
                    approved=True, scope=ApprovalScope.PROFILE, reason="approved_profile"
                ),
            )
            resolution = ApprovalResolution(
                approved=True,
                scope=ApprovalScope.PROFILE,
                approval_id=record.memory_id,
                reason="approved_profile",
            )
        elif choice == "x":
            record = self._remember(
                request,
                ApprovalResolution(
                    approved=False, scope=ApprovalScope.CAPABILITY, reason="denied_capability"
                ),
            )
            resolution = ApprovalResolution(
                approved=False,
                scope=ApprovalScope.CAPABILITY,
                approval_id=record.memory_id,
                reason="denied_capability",
            )
        else:
            resolution = ApprovalResolution(
                approved=False, scope=ApprovalScope.ONCE, reason="denied_once"
            )
        self.service.tracer.approval_resolved(request, resolution)
        return resolution

    def list_session(self, session_id: str) -> list[dict[str, Any]]:
        rows = [
            row
            for row in self.approval_store.list_subject(session_id)
            if str(row.get("gate_id") or "").startswith("mcp:")
        ]
        durable = [
            row.to_dict()
            for row in self.memory_store.list_records(active_only=False)
            if row.session_id == session_id
        ]
        return rows + durable

    def list_memory(self) -> list[dict[str, Any]]:
        return [row.to_dict() for row in self.memory_store.list_records(active_only=False)]

    def explain_memory(self, memory_id: str) -> dict[str, Any] | None:
        record = self.memory_store.explain(memory_id)
        return record.to_dict() if record is not None else None

    def revoke_memory(self, memory_id: str, *, reason: str) -> dict[str, Any] | None:
        revocation = self.memory_store.revoke(memory_id, reason=reason)
        if revocation is None:
            return None
        record = self.memory_store.explain(memory_id)
        self.service.tracer.approval_revoked(
            memory_id,
            server_id=record.server_id if record is not None else "",
            capability_name=record.capability_name if record is not None else "",
            reason=reason,
        )
        return revocation.to_dict()

    def _record_session(self, request: ApprovalRequest, decision: ApprovalDecision) -> str:
        gate_id = self._gate_id(request, decision.scope, allow=decision.approved)
        return self.approval_store.record_decision(
            subject_id=request.session_id,
            gate_id=gate_id,
            decision="approved" if decision.approved else "denied",
            approver="chat_user",
            rationale=decision.rationale or request.reason,
            metadata={
                "server_id": request.server_id,
                "capability_name": request.capability_name,
                "scope": decision.scope.value,
                "trace_id": request.trace_id,
            },
        )

    def _remember(self, request: ApprovalRequest, resolution: ApprovalResolution):
        record = self.memory_store.remember(
            request=request,
            resolution=resolution,
            constraint=self._constraint(request),
            created_by=ApprovalSource.USER,
        )
        self.service.tracer.approval_remembered(record)
        return record

    @staticmethod
    def _constraint(request: ApprovalRequest) -> ApprovalConstraint:
        return ApprovalConstraint(
            profile=request.profile,
            workspace_id=request.workspace_id,
            action_fingerprint=_fingerprint(
                {
                    "server_id": request.server_id,
                    "capability_name": request.capability_name,
                    "side_effect_class": request.side_effect_class,
                    "profile": request.profile,
                }
            ),
            safety_fingerprint=request.safety_fingerprint,
            input_summary=request.argument_preview,
        )

    def _allow_gates(self, request: ApprovalRequest) -> list[tuple[str, ApprovalScope]]:
        return [
            (self._gate_id(request, ApprovalScope.SESSION, allow=True), ApprovalScope.SESSION),
            (
                self._gate_id(request, ApprovalScope.CAPABILITY, allow=True),
                ApprovalScope.CAPABILITY,
            ),
            (self._gate_id(request, ApprovalScope.SERVER, allow=True), ApprovalScope.SERVER),
        ]

    def _deny_gates(self, request: ApprovalRequest) -> list[tuple[str, ApprovalScope]]:
        return [
            (self._gate_id(request, ApprovalScope.SESSION, allow=False), ApprovalScope.SESSION),
            (
                self._gate_id(request, ApprovalScope.CAPABILITY, allow=False),
                ApprovalScope.CAPABILITY,
            ),
            (self._gate_id(request, ApprovalScope.SERVER, allow=False), ApprovalScope.SERVER),
        ]

    @staticmethod
    def _gate_id(request: ApprovalRequest, scope: ApprovalScope, *, allow: bool) -> str:
        suffix = "allow" if allow else "deny"
        if scope == ApprovalScope.SESSION:
            return f"mcp:session:{request.server_id}:{request.capability_name}:{suffix}"
        if scope == ApprovalScope.SERVER:
            return f"mcp:server:{request.server_id}:{suffix}"
        return f"mcp:capability:{request.server_id}:{request.capability_name}:{suffix}"


def _fingerprint(payload: dict[str, Any]) -> str:
    rendered = json.dumps(payload, ensure_ascii=True, sort_keys=True)
    return hashlib.sha256(rendered.encode("utf-8")).hexdigest()[:16]
