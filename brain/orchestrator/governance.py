"""Governance pipeline for capability invocation.

Collects the pre-execution checks that the ActionGateway must run before
dispatching to an adapter:

    arg-schema validation → policy evaluation → approval gates → consent

Each check can short-circuit the pipeline with a ready-to-return ToolResult
and status label.  This keeps ActionGateway's hot path as:

    outcome = self.governance.check(...)
    if outcome.blocked:
        return outcome.result
    ...execute + log...
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

from brain.adapters import AdapterRegistry, validate_arguments
from brain.errors import RuntimeErrorCode, make_error_payload
from brain.kernel import RunContext
from brain.policies import PolicyEngine
from brain.policies.engine import PolicyDecision
from brain.runtime import ToolResult
from brain.security import ConsentStore, redact_payload

from .approvals import ApprovalStore


@dataclass
class GovernanceOutcome:
    """Result of the pre-execution governance pipeline."""

    allowed: bool
    status: str = "ok"
    result: ToolResult | None = None
    is_read_only: bool = True
    policy_decision: PolicyDecision | None = None

    @property
    def blocked(self) -> bool:
        return not self.allowed


@dataclass
class GovernanceChecker:
    """Run the validate → policy → approval → consent pipeline."""

    registry: AdapterRegistry
    allowlist: set[str]
    read_only_default: bool = True
    policy_engine: PolicyEngine | None = None
    consent_store: ConsentStore | None = None
    approval_store: ApprovalStore | None = None
    sensitive_capabilities: set[str] | None = None
    approval_queue: str = "human_review"
    approval_sla_minutes: int = 30

    def check(
        self,
        capability: str,
        args: dict[str, Any],
        *,
        run_context: RunContext,
        confirm_write: bool,
        start: float,
    ) -> GovernanceOutcome:
        actor = run_context.actor or "agent"
        session_id = run_context.session_id
        redacted_args = redact_payload(args)

        # 1. Arg-schema validation (capability contract)
        get_contract = getattr(self.registry, "get_contract", None)
        contract = get_contract(capability) if callable(get_contract) else None
        constraints = getattr(contract, "arg_constraints", {}) if contract else {}
        validation = validate_arguments(
            args if isinstance(args, dict) else {},
            constraints,
        )
        if not validation.valid:
            payload = make_error_payload(
                code=RuntimeErrorCode.ARG_SCHEMA_VIOLATION,
                message=validation.message,
                retryable=True,
                details=validation.details,
            )
            return GovernanceOutcome(
                allowed=False,
                status="rejected",
                result=ToolResult(
                    tool_name=capability,
                    status="error",
                    output=redact_payload(payload),
                    error=payload["error"],
                    risk_tags=["validation"],
                    telemetry=self._telemetry(start, run_context),
                ),
            )

        # 2. Policy evaluation
        policy = self.policy_engine or PolicyEngine(
            allowlist=self.allowlist,
            read_only_default=self.read_only_default,
        )
        is_read_only = self.registry.is_read_only(capability)
        runtime_context: dict[str, Any] = {
            "action": capability,
            "args": redacted_args,
            "session_id": session_id,
            "actor": actor,
            "run_context": run_context.to_dict(),
        }
        if isinstance(redacted_args, dict):
            runtime_context.update(redacted_args)

        decision = policy.evaluate(
            capability,
            json.dumps(redacted_args, ensure_ascii=True, sort_keys=True),
            is_read_only=is_read_only,
            confirm_write=confirm_write,
            intent=str(args.get("intent", "")) if isinstance(args, dict) else None,
            task=capability,
            runtime_context=runtime_context,
        )

        # 3. Approval gates (checked before denial so gate metadata wins)
        if decision.approval_gates:
            subject_id = session_id or actor
            pending_gate = next(
                (
                    gate
                    for gate in decision.approval_gates
                    if not self.approval_store
                    or not self.approval_store.is_approved(subject_id, gate)
                ),
                None,
            )
            if pending_gate:
                if self.approval_store is not None:
                    self.approval_store.record_decision(
                        subject_id=subject_id,
                        gate_id=pending_gate,
                        decision="requested",
                        approver=None,
                        metadata={"capability": capability},
                    )
                payload = {
                    "status": "paused",
                    "reason": "approval_required",
                    "approval_gate": pending_gate,
                    "handoff": {
                        "queue": self.approval_queue,
                        "sla_minutes": self.approval_sla_minutes,
                    },
                }
                return GovernanceOutcome(
                    allowed=False,
                    status="blocked",
                    result=ToolResult(
                        tool_name=capability,
                        status="paused",
                        output=redact_payload(payload),
                        risk_tags=["approval_required"],
                        telemetry=self._telemetry(start, run_context),
                    ),
                    is_read_only=is_read_only,
                    policy_decision=decision,
                )

        # 4. Policy denial (after approval gates)
        if not decision.allowed:
            payload = make_error_payload(
                code=decision.policy_error_code or RuntimeErrorCode.POLICY_DENIED,
                message=decision.reason,
                retryable=False,
                details={
                    "active_policy_rules": list(decision.active_policy_rules),
                    "approval_gates": list(decision.approval_gates),
                },
            )
            status = "blocked" if decision.require_confirmation else "rejected"
            return GovernanceOutcome(
                allowed=False,
                status=status,
                result=ToolResult(
                    tool_name=capability,
                    status="error",
                    output=redact_payload(payload),
                    error=payload["error"],
                    risk_tags=["policy_denied"],
                    telemetry=self._telemetry(start, run_context),
                ),
                is_read_only=is_read_only,
                policy_decision=decision,
            )

        # 5. Consent for sensitive capabilities
        if (
            self.consent_store
            and self.sensitive_capabilities
            and capability in self.sensitive_capabilities
        ):
            subject_id = session_id or actor
            if not self.consent_store.has_grant(subject_id=subject_id, scope=capability):
                payload = make_error_payload(
                    code=RuntimeErrorCode.CONSENT_REQUIRED,
                    message=f"Consent required for sensitive capability: {capability}",
                    retryable=True,
                    details={"capability": capability, "subject_id": subject_id},
                )
                return GovernanceOutcome(
                    allowed=False,
                    status="blocked",
                    result=ToolResult(
                        tool_name=capability,
                        status="error",
                        output=redact_payload(payload),
                        error=payload["error"],
                        risk_tags=["consent_required"],
                        telemetry=self._telemetry(start, run_context),
                    ),
                    is_read_only=is_read_only,
                    policy_decision=decision,
                )

        return GovernanceOutcome(
            allowed=True,
            is_read_only=is_read_only,
            policy_decision=decision,
        )

    @staticmethod
    def _telemetry(start: float, run_context: RunContext) -> dict[str, Any]:
        telemetry: dict[str, Any] = {"latency_ms": int((time.perf_counter() - start) * 1000)}
        if run_context.trace_id:
            telemetry["trace_id"] = run_context.trace_id
        return telemetry
