"""Governed action gateway with allowlist, consent, and redaction.

The gateway is a thin executor: it delegates pre-execution checks to
:class:`GovernanceChecker` and focuses on dispatch, result normalization,
and event logging.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from brain.adapters import AdapterRegistry
from brain.errors import RuntimeErrorCode, make_error_payload
from brain.kernel import RunContext
from brain.obs import GLOBAL_METRICS, log_event, span
from brain.policies import PolicyEngine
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
        if outcome.blocked:
            assert outcome.result is not None  # narrow for type checkers
            self._log(
                capability,
                redacted_args,
                outcome.result.to_legacy_dict(),
                outcome.status,
                start,
                session_id,
                actor,
                trace_id=run_context.trace_id,
                metadata=self._event_metadata(run_context),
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
                    self._log(
                        capability,
                        redacted_args,
                        result.to_legacy_dict(),
                        "rejected",
                        start,
                        session_id,
                        actor,
                        trace_id=run_context.trace_id,
                        metadata=self._event_metadata(run_context),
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
            except Exception as exc:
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

        self._log(
            capability,
            redacted_args,
            result.to_legacy_dict(),
            status,
            start,
            session_id,
            actor,
            trace_id=run_context.trace_id,
            metadata=self._event_metadata(run_context),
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

    @staticmethod
    def _event_metadata(run_context: RunContext) -> dict[str, Any]:
        return {
            "permission_mode": run_context.permission_mode,
            "policy_profile": run_context.policy_profile,
            "workspace": run_context.workspace,
            "provider": run_context.provider,
            "model": run_context.model,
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
        self.event_log.log_event(
            event_type="action_gateway.invoke",
            actor=actor,
            session_id=session_id,
            inputs={"capability": capability, "args": args},
            outputs=result,
            status=status,
            latency_ms=latency_ms,
            trace_id=trace_id,
            metadata=metadata,
        )
