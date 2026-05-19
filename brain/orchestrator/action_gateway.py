"""Governed action gateway with allowlist, consent, and redaction.

The gateway is a thin executor: it delegates pre-execution checks to
:class:`GovernanceChecker` and focuses on dispatch, result normalization,
and event logging.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from brain.adapters import AdapterRegistry
from brain.contracts import ToolCallEnvelope, ToolResultEnvelope
from brain.errors import RuntimeErrorCode, make_error_payload
from brain.kernel import RunContext
from brain.obs import GLOBAL_METRICS, log_event, span
from brain.policies import (
    ApprovalMode,
    PolicyDecision,
    PolicyEngine,
    approval_mode_for_permission,
    canonical_approval_mode,
    parse_permission_mode,
)
from brain.runtime import ToolResult
from brain.security import ConsentStore, redact_payload
from brain.state import EventLog

from .approvals import ApprovalStore
from .governance import GovernanceChecker


@dataclass
class ActionGateway:
    registry: AdapterRegistry
    event_log: EventLog
    allowlist: set[str]
    read_only_default: bool = True
    policy_engine: PolicyEngine | None = None
    consent_store: ConsentStore | None = None
    approval_store: ApprovalStore | None = None
    sensitive_capabilities: set[str] | None = None
    approval_queue: str = "human_review"
    approval_sla_minutes: int = 30

    def invoke(
        self,
        capability: str,
        args: dict[str, Any],
        session_id: str | None = None,
        confirm_write: bool = False,
        actor: str = "agent",
    ) -> dict[str, Any]:
        tool_result = self.invoke_with_context(
            capability,
            args,
            run_context=RunContext(
                session_id=session_id,
                actor=actor,
                permission_mode="auto_edit" if confirm_write else "ask",
                metadata={"source": "ActionGateway.invoke"},
            ),
            confirm_write=confirm_write,
        )
        return tool_result.to_legacy_dict()

    def invoke_with_context(
        self,
        capability: str,
        args: dict[str, Any],
        *,
        run_context: RunContext,
        confirm_write: bool = False,
    ) -> ToolResult:
        start = time.perf_counter()
        actor = run_context.actor or "agent"
        session_id = run_context.session_id
        redacted_args = redact_payload(args)

        outcome = self._governance().check(
            capability,
            args,
            run_context=run_context,
            confirm_write=confirm_write,
            start=start,
        )
        tool_call = self._tool_call_envelope(
            capability,
            redacted_args,
            run_context=run_context,
            outcome=outcome,
        )
        event_metadata = self._event_metadata(
            run_context,
            tool_call_envelope=tool_call,
            policy_decision=outcome.policy_decision,
        )
        if outcome.blocked:
            assert outcome.result is not None  # narrow for type checkers
            self._attach_envelope_telemetry(outcome.result, tool_call)
            tool_result = self._tool_result_envelope(
                tool_call,
                outcome.result,
                status=outcome.status,
                start=start,
                policy_decision=outcome.policy_decision,
            )
            self._log(
                capability,
                redacted_args,
                outcome.result.to_legacy_dict(),
                outcome.status,
                start,
                session_id,
                actor,
                trace_id=run_context.trace_id,
                metadata=event_metadata,
                tool_call_envelope=tool_call,
                tool_result_envelope=tool_result,
            )
            return outcome.result

        is_read_only = outcome.is_read_only
        with span(f"action_gateway.{capability}", trace_id=session_id):
            try:
                if hasattr(self.registry, "capabilities") and capability not in getattr(
                    self.registry, "capabilities"
                ):
                    payload = make_error_payload(
                        code=RuntimeErrorCode.TOOL_NOT_FOUND,
                        message=f"Unknown capability: {capability}",
                        retryable=False,
                        details={"capability": capability},
                    )
                    result = ToolResult(
                        tool_name=capability,
                        status="error",
                        output=redact_payload(payload),
                        error=payload["error"],
                        telemetry=self._telemetry(start, run_context),
                    )
                    self._attach_envelope_telemetry(result, tool_call)
                    self._log(
                        capability,
                        redacted_args,
                        result.to_legacy_dict(),
                        "rejected",
                        start,
                        session_id,
                        actor,
                        trace_id=run_context.trace_id,
                        metadata=event_metadata,
                        tool_call_envelope=tool_call,
                        tool_result_envelope=self._tool_result_envelope(
                            tool_call,
                            result,
                            status="rejected",
                            start=start,
                            policy_decision=outcome.policy_decision,
                        ),
                    )
                    return result
                raw_result = self.registry.execute(capability, args)
                if not isinstance(raw_result, dict):
                    raw_result = {"value": raw_result}
                if "error" in raw_result and "error_code" not in raw_result:
                    raw_result = make_error_payload(
                        code=RuntimeErrorCode.ADAPTER_ERROR,
                        message=str(raw_result.get("error", "Adapter returned an error")),
                        retryable=False,
                        details={"capability": capability},
                    )
                error_text = (
                    str(raw_result.get("error")) if raw_result.get("error") is not None else None
                )
                result = ToolResult(
                    tool_name=capability,
                    status="error" if error_text else str(raw_result.get("status") or "ok"),
                    output=redact_payload(raw_result),
                    error=error_text,
                    artifacts=self._extract_artifacts(raw_result),
                    citations=self._extract_citations(raw_result),
                    mutations=self._extract_mutations(raw_result),
                    risk_tags=[] if is_read_only else ["write"],
                    telemetry=self._telemetry(start, run_context),
                )
                status = "failed" if error_text else "completed"
            except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
                payload = make_error_payload(
                    code=RuntimeErrorCode.TOOL_EXECUTION_FAILED,
                    message=str(exc),
                    retryable=False,
                    details={"capability": capability},
                )
                result = ToolResult(
                    tool_name=capability,
                    status="error",
                    output=redact_payload(payload),
                    error=payload["error"],
                    risk_tags=[] if is_read_only else ["write"],
                    telemetry=self._telemetry(start, run_context),
                )
                status = "failed"

        self._attach_envelope_telemetry(result, tool_call)
        tool_result = self._tool_result_envelope(
            tool_call,
            result,
            status=status,
            start=start,
            policy_decision=outcome.policy_decision,
        )
        self._log(
            capability,
            redacted_args,
            result.to_legacy_dict(),
            status,
            start,
            session_id,
            actor,
            trace_id=run_context.trace_id,
            metadata=event_metadata,
            tool_call_envelope=tool_call,
            tool_result_envelope=tool_result,
        )
        return result

    # -- helpers ---------------------------------------------------------

    def _governance(self) -> GovernanceChecker:
        return GovernanceChecker(
            registry=self.registry,
            allowlist=self.allowlist,
            read_only_default=self.read_only_default,
            policy_engine=self.policy_engine,
            consent_store=self.consent_store,
            approval_store=self.approval_store,
            sensitive_capabilities=self.sensitive_capabilities,
            approval_queue=self.approval_queue,
            approval_sla_minutes=self.approval_sla_minutes,
        )

    @staticmethod
    def _telemetry(start: float, run_context: RunContext) -> dict[str, Any]:
        telemetry: dict[str, Any] = {"latency_ms": int((time.perf_counter() - start) * 1000)}
        if run_context.trace_id:
            telemetry["trace_id"] = run_context.trace_id
        return telemetry

    @staticmethod
    def _extract_artifacts(output: dict[str, Any]) -> list[str]:
        artifacts: list[str] = []
        value = output.get("artifacts")
        if isinstance(value, list):
            for item in value:
                if isinstance(item, str) and item.strip():
                    artifacts.append(item.strip())
        path = output.get("path")
        if isinstance(path, str) and path.strip():
            artifacts.append(path.strip())
        return sorted(set(artifacts))

    @staticmethod
    def _extract_citations(output: dict[str, Any]) -> list[dict[str, Any]]:
        citations = output.get("citations")
        if not isinstance(citations, list):
            return []
        return [item for item in citations if isinstance(item, dict)]

    @staticmethod
    def _extract_mutations(output: dict[str, Any]) -> list[str]:
        mutations = output.get("mutations")
        if not isinstance(mutations, list):
            return []
        return [item for item in mutations if isinstance(item, str) and item.strip()]

    def _tool_call_envelope(
        self,
        capability: str,
        redacted_args: dict[str, Any],
        *,
        run_context: RunContext,
        outcome: Any,
    ) -> ToolCallEnvelope:
        contract = self._capability_contract(capability)
        highest_mode = self._highest_approval_mode(
            is_read_only=outcome.is_read_only,
            contract=contract,
        )
        requested_mode = self._requested_approval_mode(run_context)
        return ToolCallEnvelope(
            tool_call_id=f"tool_{uuid4().hex}",
            run_id=run_context.run_id,
            trace_id=run_context.trace_id,
            session_id=run_context.session_id or None,
            capability_id=capability,
            args=redacted_args,
            principal_chain=run_context.principal_chain,
            approval_mode_requested=requested_mode.value,
            approval_mode_effective=highest_mode.value,
            approval_mode_highest=highest_mode.value,
            policy_decision_id=self._policy_decision_id(outcome.policy_decision),
            evidence_refs=self._extract_evidence_refs(redacted_args),
            idempotency_key=self._idempotency_key(
                capability,
                redacted_args,
                run_context=run_context,
                contract=contract,
            ),
            auth_ref=self._auth_ref(run_context),
            metadata={
                "contract_schema_version": getattr(contract, "schema_version", "")
                if contract
                else "",
                "data_classes": list(getattr(contract, "data_classes", ()) if contract else ()),
                "timeout_ms": getattr(contract, "timeout_ms", None) if contract else None,
            },
        )

    @staticmethod
    def _tool_result_envelope(
        tool_call: ToolCallEnvelope,
        result: ToolResult,
        *,
        status: str,
        start: float,
        policy_decision: PolicyDecision | None,
    ) -> ToolResultEnvelope:
        allowed_statuses = {"ok", "error", "paused", "completed", "failed", "rejected", "blocked"}
        envelope_status = status if status in allowed_statuses else result.status
        if envelope_status not in allowed_statuses:
            envelope_status = "failed" if result.error else "completed"
        return ToolResultEnvelope(
            tool_call_id=tool_call.tool_call_id,
            run_id=tool_call.run_id,
            trace_id=tool_call.trace_id,
            session_id=tool_call.session_id,
            capability_id=tool_call.capability_id,
            status=envelope_status,
            output=dict(result.output),
            error=result.error,
            artifacts=list(result.artifacts),
            citations=list(result.citations),
            mutations=list(result.mutations),
            risk_tags=list(result.risk_tags),
            policy_decision_id=ActionGateway._policy_decision_id(policy_decision),
            latency_ms=int((time.perf_counter() - start) * 1000),
            metadata={
                "tool_status": result.status,
                "telemetry": dict(result.telemetry),
            },
        )

    def _capability_contract(self, capability: str) -> Any:
        get_contract = getattr(self.registry, "get_contract", None)
        return get_contract(capability) if callable(get_contract) else None

    @staticmethod
    def _requested_approval_mode(run_context: RunContext) -> ApprovalMode:
        raw_mode = run_context.metadata.get("approval_mode")
        if isinstance(raw_mode, str) and raw_mode.strip():
            return canonical_approval_mode(raw_mode)
        try:
            permission_mode = parse_permission_mode(run_context.permission_mode)
            return canonical_approval_mode(approval_mode_for_permission(permission_mode))
        except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return ApprovalMode.LOCAL_WRITE

    @staticmethod
    def _highest_approval_mode(
        *,
        is_read_only: bool,
        contract: Any,
    ) -> ApprovalMode:
        raw_mode = getattr(contract, "approval_mode", None) if contract else None
        if raw_mode:
            try:
                return canonical_approval_mode(raw_mode)
            except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass
        return ApprovalMode.READ_ONLY if is_read_only else ApprovalMode.LOCAL_WRITE

    @staticmethod
    def _policy_decision_id(policy_decision: PolicyDecision | None) -> str | None:
        return getattr(policy_decision, "decision_id", None) if policy_decision else None

    @staticmethod
    def _policy_metadata(policy_decision: PolicyDecision | None) -> dict[str, Any]:
        if policy_decision is None:
            return {}
        return {
            "decision_id": policy_decision.decision_id,
            "allowed": policy_decision.allowed,
            "reason": policy_decision.reason,
            "require_confirmation": policy_decision.require_confirmation,
            "prohibitions": list(policy_decision.prohibitions),
            "proof_obligations": list(policy_decision.proof_obligations),
            "approval_gates": list(policy_decision.approval_gates),
            "active_policy_rules": list(policy_decision.active_policy_rules),
            "policy_error_code": policy_decision.policy_error_code,
        }

    @staticmethod
    def _idempotency_key(
        capability: str,
        redacted_args: dict[str, Any],
        *,
        run_context: RunContext,
        contract: Any,
    ) -> str | None:
        if not bool(getattr(contract, "idempotency_required", False)):
            return None
        explicit = redacted_args.get("idempotency_key")
        if isinstance(explicit, str) and explicit.strip():
            return explicit.strip()
        payload = repr(
            (
                run_context.run_id,
                capability,
                sorted(redacted_args.items(), key=lambda item: str(item[0])),
            )
        )
        return f"idem_{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:32]}"

    @staticmethod
    def _extract_evidence_refs(args: dict[str, Any]) -> list[str]:
        refs: list[str] = []
        for key in ("evidence_refs", "evidence_ids", "citation_refs"):
            value = args.get(key)
            if isinstance(value, list):
                refs.extend(str(item).strip() for item in value if str(item).strip())
        value = args.get("evidence_ref")
        if isinstance(value, str) and value.strip():
            refs.append(value.strip())
        return sorted(set(refs))

    @staticmethod
    def _auth_ref(run_context: RunContext) -> str | None:
        metadata_ref = run_context.metadata.get("auth_ref")
        if isinstance(metadata_ref, str) and metadata_ref.strip():
            return metadata_ref.strip()
        claim = run_context.agent_identity_claim
        for key in ("claim_id", "jti", "kid", "agent_id"):
            value = claim.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    @staticmethod
    def _attach_envelope_telemetry(result: ToolResult, tool_call: ToolCallEnvelope) -> None:
        result.telemetry.setdefault("tool_call_id", tool_call.tool_call_id)
        if tool_call.policy_decision_id:
            result.telemetry.setdefault("policy_decision_id", tool_call.policy_decision_id)

    @staticmethod
    def _event_metadata(
        run_context: RunContext,
        *,
        tool_call_envelope: ToolCallEnvelope,
        policy_decision: PolicyDecision | None,
    ) -> dict[str, Any]:
        return {
            "permission_mode": run_context.permission_mode,
            "approval_mode_requested": tool_call_envelope.approval_mode_requested,
            "approval_mode_effective": tool_call_envelope.approval_mode_effective,
            "approval_mode_highest": tool_call_envelope.approval_mode_highest,
            "tool_call_id": tool_call_envelope.tool_call_id,
            "policy_decision_id": tool_call_envelope.policy_decision_id,
            "policy_profile": run_context.policy_profile,
            "workspace": run_context.workspace,
            "provider": run_context.provider,
            "model": run_context.model,
            "run_id": run_context.run_id,
            "policy_decision": ActionGateway._policy_metadata(policy_decision),
        }

    def _log(
        self,
        capability: str,
        args: dict[str, Any],
        result: dict[str, Any],
        status: str,
        start: float,
        session_id: str | None,
        actor: str,
        trace_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        tool_call_envelope: ToolCallEnvelope | None = None,
        tool_result_envelope: ToolResultEnvelope | None = None,
    ) -> None:
        latency_ms = int((time.perf_counter() - start) * 1000)
        GLOBAL_METRICS.incr(f"gateway.{capability}.{status}")
        GLOBAL_METRICS.timing(f"gateway.{capability}.latency_ms", latency_ms)
        corr_id = session_id or f"corr_{capability}"
        log_event(
            "action_gateway.invoke",
            correlation_id=corr_id,
            capability=capability,
            status=status,
            latency_ms=latency_ms,
        )
        inputs: dict[str, Any] = {"capability": capability, "args": args}
        if tool_call_envelope is not None:
            inputs["tool_call"] = tool_call_envelope.model_dump(mode="json")
        outputs: dict[str, Any] = dict(result)
        if tool_result_envelope is not None:
            outputs["tool_result"] = tool_result_envelope.model_dump(mode="json")
        self.event_log.log_event(
            event_type="action_gateway.invoke",
            actor=actor,
            session_id=session_id,
            inputs=inputs,
            outputs=outputs,
            status=status,
            latency_ms=latency_ms,
            trace_id=trace_id,
            metadata=metadata,
        )
