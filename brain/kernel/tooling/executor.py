"""ToolExecutor — governed, traced, retrying tool execution.

The ToolExecutor is the kernel's single choke-point for tool calls.
Every call goes through:
  1. Registry lookup (spec must exist)
  2. Policy evaluation (deny / require-approval / allow)
  3. Availability and callable checks
  4. Budget check (remaining tool calls in RunContext)
  5. Execution (callable from registry, with timeout + retry)
  6. Emit structured log / trace
  7. Update RunContext accumulators
  8. Return ToolResult
"""

from __future__ import annotations

import json
import logging
import signal
import threading
import time
from typing import Any, Callable, Literal

from brain.kernel.contracts import SafetyClass, ToolErrorCode, ToolResult, ToolSpec
from brain.kernel.hook_registry import HookRegistry, get_hook_registry
from brain.kernel.metrics import record_tool_call
from brain.kernel.run_context import RunContext
from brain.kernel.tooling.permissions import PolicyAction, PolicyDecision, ToolPolicy
from brain.kernel.tooling.registry import ToolRegistry
from brain.runtime.tool_contract_baselines import (
    ToolContractBaselineStore,
    ToolContractSnapshot,
)

logger = logging.getLogger(__name__)


class _ToolExecutionTimeout(TimeoutError):
    """Raised internally when a tool call exceeds its declared timeout."""


class ToolExecutor:
    """Governed tool execution engine.

    Usage::

        executor = ToolExecutor(registry=registry, policy=policy)
        result = executor.execute(ctx, tool_id="vault.read", args={"path": "..."})
    """

    def __init__(
        self,
        registry: ToolRegistry,
        policy: ToolPolicy | None = None,
        event_log: Any = None,  # brain.state.EventLog | None
        hook_registry: HookRegistry | None = None,
        contract_enforcement: Literal["off", "observe", "enforce"] = "observe",
        contract_baseline_store: ToolContractBaselineStore | None = None,
        contract_baseline_surface: str = "kernel",
    ) -> None:
        if contract_enforcement not in {"off", "observe", "enforce"}:
            raise ValueError("contract_enforcement must be one of: off, observe, enforce")
        self._registry = registry
        self._policy = policy or ToolPolicy.normal()
        self._event_log = event_log
        self._hooks = hook_registry or get_hook_registry()
        self._contract_enforcement = contract_enforcement
        self._contract_baseline_store = contract_baseline_store
        self._contract_baseline_surface = contract_baseline_surface

    # -----------------------------------------------------------------------
    # Main entry point
    # -----------------------------------------------------------------------

    def execute(
        self,
        ctx: RunContext,
        tool_id: str,
        args: dict[str, Any],
        *,
        override_fn: Callable[..., Any] | None = None,
    ) -> ToolResult:
        """Execute tool *tool_id* with *args* under governance.

        Args:
            ctx: The current RunContext (budget + trace IDs are updated in-place).
            tool_id: The tool to invoke.
            args: Keyword arguments passed to the tool callable.
            override_fn: Optional callable that overrides the registered function
                         (useful for testing without touching the registry).

        Returns:
            A ToolResult (success or error).
        """
        span_id = ctx.next_span_id()
        start = time.perf_counter()

        # ── 1. Registry lookup ─────────────────────────────────────────────
        spec = self._registry.get(tool_id)
        if spec is None:
            result = ToolResult.error(
                tool_id=tool_id,
                code=ToolErrorCode.NOT_FOUND,
                message=f"Tool {tool_id!r} not found in registry.",
                trace_id=ctx.trace_id,
                span_id=span_id,
            )
            self._emit(ctx, tool_id, args, result)
            return result

        contract_status = self._contract_status(tool_id, spec)
        if self._should_deny_contract_mismatch(spec, contract_status):
            decision = PolicyDecision(
                PolicyAction.DENY,
                reason=self._contract_denial_reason(tool_id, contract_status),
                gate_id=f"contract:{tool_id}",
            )
            result = ToolResult.error(
                tool_id=tool_id,
                code=ToolErrorCode.PERMISSION_DENIED,
                message=decision.reason,
                trace_id=ctx.trace_id,
                span_id=span_id,
            )
            self._emit(
                ctx,
                tool_id,
                args,
                result,
                spec=spec,
                decision=decision,
                contract_status=contract_status,
            )
            return result

        # ── 2. Policy evaluation ───────────────────────────────────────────
        decision = self._policy.evaluate(
            spec,
            ctx.agent_name,
            args,
            identity_scopes=ctx.agent_identity_scopes(),
        )
        if not decision.allowed:
            if decision.action == PolicyAction.REQUIRE_APPROVAL:
                result = ToolResult.error(
                    tool_id=tool_id,
                    code=ToolErrorCode.PERMISSION_DENIED,
                    message=f"Approval required: {decision.reason}",
                    trace_id=ctx.trace_id,
                    span_id=span_id,
                )
                self._emit(
                    ctx,
                    tool_id,
                    args,
                    result,
                    spec=spec,
                    decision=decision,
                    contract_status=contract_status,
                )
                return result
            result = ToolResult.error(
                tool_id=tool_id,
                code=ToolErrorCode.PERMISSION_DENIED,
                message=decision.reason,
                trace_id=ctx.trace_id,
                span_id=span_id,
            )
            self._emit(
                ctx,
                tool_id,
                args,
                result,
                spec=spec,
                decision=decision,
                contract_status=contract_status,
            )
            return result

        # ── 3. Availability check ─────────────────────────────────────────
        if not self._registry.is_available(tool_id):
            result = ToolResult.error(
                tool_id=tool_id,
                code=ToolErrorCode.UNAVAILABLE,
                message=f"Tool {tool_id!r} is not available in the current runtime.",
                trace_id=ctx.trace_id,
                span_id=span_id,
            )
            self._emit(
                ctx,
                tool_id,
                args,
                result,
                spec=spec,
                decision=decision,
                contract_status=contract_status,
            )
            return result

        # ── 4. Locate callable ────────────────────────────────────────────
        fn = override_fn or self._registry.get_callable(tool_id)
        if fn is None:
            result = ToolResult.error(
                tool_id=tool_id,
                code=ToolErrorCode.NOT_FOUND,
                message=f"Tool {tool_id!r} has no registered callable.",
                trace_id=ctx.trace_id,
                span_id=span_id,
            )
            self._emit(
                ctx,
                tool_id,
                args,
                result,
                spec=spec,
                decision=decision,
                contract_status=contract_status,
            )
            return result

        # ── 5. Budget check — atomic claim (thread-safe under parallel waves) ─
        if not ctx.budget.claim_tool_call():
            result = ToolResult.error(
                tool_id=tool_id,
                code=ToolErrorCode.BUDGET_EXCEEDED,
                message="Tool call budget exhausted for this run.",
                trace_id=ctx.trace_id,
                span_id=span_id,
            )
            self._emit(
                ctx,
                tool_id,
                args,
                result,
                spec=spec,
                decision=decision,
                contract_status=contract_status,
            )
            return result

        # ── 6. Pre-hooks ──────────────────────────────────────────────────
        for pre in self._hooks.pre_hooks_for(tool_id):
            try:
                override = pre.before(spec, args, ctx)
                if override is not None:
                    args = override
            except Exception as hook_exc:  # noqa: BLE001
                latency = (time.perf_counter() - start) * 1000
                result = ToolResult.error(
                    tool_id=tool_id,
                    code=ToolErrorCode.PERMISSION_DENIED,
                    message=f"Pre-hook cancelled execution: {hook_exc}",
                    latency_ms=latency,
                    trace_id=ctx.trace_id,
                    span_id=span_id,
                )
                self._emit(
                    ctx,
                    tool_id,
                    args,
                    result,
                    spec=spec,
                    decision=decision,
                    contract_status=contract_status,
                )
                return result

        # ── 7. Execute with retry ─────────────────────────────────────────
        max_retries = spec.max_retries
        retries = 0
        last_error: Exception | None = None

        while retries <= max_retries:
            try:
                raw = self._call_with_timeout(fn, args, timeout_ms=spec.timeout_ms)
                data = raw if isinstance(raw, dict) else {"result": raw}
                latency = (time.perf_counter() - start) * 1000
                if latency > spec.timeout_ms:
                    ctx.budget.add_latency(latency)
                    result = ToolResult.error(
                        tool_id=tool_id,
                        code=ToolErrorCode.TIMEOUT,
                        message=(
                            f"Tool {tool_id!r} exceeded timeout of {spec.timeout_ms}ms "
                            f"(latency={latency:.1f}ms)."
                        ),
                        latency_ms=latency,
                        retries=retries,
                        trace_id=ctx.trace_id,
                        span_id=span_id,
                    )
                    self._emit(
                        ctx,
                        tool_id,
                        args,
                        result,
                        spec=spec,
                        decision=decision,
                        contract_status=contract_status,
                    )
                    return result
                ctx.budget.add_latency(latency)
                result = ToolResult.ok(
                    tool_id=tool_id,
                    data=data,
                    latency_ms=latency,
                    trace_id=ctx.trace_id,
                    span_id=span_id,
                )
                # --- Post-hooks ---
                for post in self._hooks.post_hooks_for(tool_id):
                    try:
                        result = post.after(spec, result, ctx)
                    except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
                        pass  # Post-hooks must not break result delivery
                self._emit(
                    ctx,
                    tool_id,
                    args,
                    result,
                    spec=spec,
                    decision=decision,
                    contract_status=contract_status,
                )
                return result

            except _ToolExecutionTimeout as exc:
                latency = (time.perf_counter() - start) * 1000
                ctx.budget.add_latency(latency)
                result = ToolResult.error(
                    tool_id=tool_id,
                    code=ToolErrorCode.TIMEOUT,
                    message=str(exc),
                    latency_ms=latency,
                    retries=retries,
                    trace_id=ctx.trace_id,
                    span_id=span_id,
                )
                self._emit(
                    ctx,
                    tool_id,
                    args,
                    result,
                    spec=spec,
                    decision=decision,
                    contract_status=contract_status,
                )
                return result

            except Exception as exc:  # noqa: BLE001
                last_error = exc
                retries += 1
                logger.warning(
                    "ToolExecutor: %s attempt %d/%d failed: %s",
                    tool_id,
                    retries,
                    max_retries + 1,
                    exc,
                )

        # All retries exhausted
        latency = (time.perf_counter() - start) * 1000
        ctx.budget.add_latency(latency)
        result = ToolResult.error(
            tool_id=tool_id,
            code=ToolErrorCode.UNEXPECTED,
            message=str(last_error or "unknown error"),
            latency_ms=latency,
            retries=retries,
            trace_id=ctx.trace_id,
            span_id=span_id,
        )
        self._emit(
            ctx,
            tool_id,
            args,
            result,
            spec=spec,
            decision=decision,
            contract_status=contract_status,
        )
        return result

    def _contract_status(self, tool_id: str, spec: ToolSpec) -> dict[str, Any]:
        if self._contract_enforcement == "off":
            current = spec.contract_fingerprint()
            return {
                "tool_id": tool_id,
                "status": "unchecked",
                "current_fingerprint": current,
                "registered_fingerprint": current,
                "mismatch": False,
                "mode": "off",
                "startup_status": "unchecked",
                "startup_mismatch": False,
                "baseline_status": "unchecked",
                "baseline_mismatch": False,
                "baseline_unapproved": False,
                "approved_fingerprint": "",
                "approved_by": "",
                "approved_at": "",
                "approved_reason": "",
            }
        status = self._registry.contract_status(tool_id)
        status["mode"] = self._contract_enforcement
        status["startup_status"] = status.get("status", "unknown")
        status["startup_mismatch"] = bool(status.get("mismatch", False))
        self._attach_contract_baseline_status(tool_id, spec, status)
        return status

    def _attach_contract_baseline_status(
        self,
        tool_id: str,
        spec: ToolSpec,
        status: dict[str, Any],
    ) -> None:
        status.setdefault("baseline_status", "unchecked")
        status.setdefault("baseline_mismatch", False)
        status.setdefault("baseline_unapproved", False)
        status.setdefault("approved_fingerprint", "")
        status.setdefault("approved_by", "")
        status.setdefault("approved_at", "")
        status.setdefault("approved_reason", "")
        if self._contract_baseline_store is None:
            return

        metadata = spec.metadata if isinstance(spec.metadata, dict) else {}
        snapshot = ToolContractSnapshot(
            surface=self._contract_baseline_surface,
            tool_name=tool_id,
            contract_fingerprint=str(
                status.get("current_fingerprint") or spec.contract_fingerprint()
            ),
            contract_payload=spec.contract_payload(),
            safety_class=spec.safety_class.value,
            side_effect_level=str(metadata.get("side_effect_level") or spec.safety_class.value),
            source=str(metadata.get("adapter_kind") or metadata.get("transport") or "kernel"),
            metadata={
                "requires_permission": list(spec.requires_permission),
                "allowlisted_agents": list(spec.allowlisted_agents),
                "startup_contract_status": status.get("startup_status", "unknown"),
                "startup_contract_mismatch": bool(status.get("startup_mismatch", False)),
            },
        )
        try:
            comparison = self._contract_baseline_store.compare_one(snapshot)
        except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            status.update(
                {
                    "status": ("mismatch" if status.get("startup_mismatch") else "baseline_error"),
                    "baseline_status": "baseline_error",
                    "baseline_error": str(exc),
                    "baseline_unapproved": True,
                }
            )
            return

        baseline_unapproved = comparison.status in {"new", "mismatch"}
        status.update(
            {
                "baseline_status": comparison.status,
                "baseline_mismatch": comparison.status == "mismatch",
                "baseline_unapproved": baseline_unapproved,
                "approved_fingerprint": comparison.approved_contract_fingerprint,
                "approved_by": comparison.approved_by,
                "approved_at": comparison.approved_at,
                "approved_reason": comparison.approved_reason,
            }
        )
        if status.get("startup_mismatch"):
            return
        if comparison.status == "mismatch":
            status["status"] = "mismatch"
            status["mismatch"] = True
            return
        if comparison.status == "new":
            status["status"] = "new"
            status["mismatch"] = False

    def _should_deny_contract_mismatch(
        self,
        spec: ToolSpec,
        contract_status: dict[str, Any],
    ) -> bool:
        if self._contract_enforcement != "enforce":
            return False
        if not self._is_high_risk_contract(spec):
            return False
        baseline_status = str(contract_status.get("baseline_status") or "")
        if baseline_status in {"new", "mismatch", "baseline_error"}:
            return True
        return bool(contract_status.get("mismatch"))

    @staticmethod
    def _is_high_risk_contract(spec: ToolSpec) -> bool:
        side_effect_level = str(spec.metadata.get("side_effect_level", "")).lower()
        if side_effect_level in {"local_write", "network", "external_write", "destructive"}:
            return True
        return spec.safety_class in {
            SafetyClass.LOCAL_WRITE,
            SafetyClass.NETWORK,
            SafetyClass.DESTRUCTIVE,
        }

    @staticmethod
    def _contract_denial_reason(tool_id: str, contract_status: dict[str, Any]) -> str:
        baseline_status = str(contract_status.get("baseline_status") or "")
        if baseline_status == "new":
            return f"Tool {tool_id!r} contract has no approved baseline."
        if baseline_status == "mismatch":
            return f"Tool {tool_id!r} contract does not match its approved baseline."
        if baseline_status == "baseline_error":
            detail = str(contract_status.get("baseline_error") or "unknown error")
            return f"Tool {tool_id!r} contract baseline check failed: {detail}"
        return f"Tool {tool_id!r} contract fingerprint changed after registration."

    def _call_with_timeout(
        self,
        fn: Callable[..., Any],
        args: dict[str, Any],
        *,
        timeout_ms: int,
    ) -> Any:
        """Invoke *fn* with a same-thread timeout when the runtime supports it."""
        timeout_s = max(timeout_ms / 1000.0, 0.001)
        if threading.current_thread() is not threading.main_thread() or not hasattr(
            signal, "setitimer"
        ):
            return fn(**args)

        def _handle_timeout(_signum: int, _frame: Any) -> None:
            raise _ToolExecutionTimeout(f"Tool execution exceeded timeout of {timeout_ms}ms.")

        previous_handler = signal.getsignal(signal.SIGALRM)
        previous_timer = signal.setitimer(signal.ITIMER_REAL, 0)
        call_started = time.perf_counter()
        signal.signal(signal.SIGALRM, _handle_timeout)
        signal.setitimer(signal.ITIMER_REAL, timeout_s)
        try:
            return fn(**args)
        finally:
            elapsed = time.perf_counter() - call_started
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous_handler)
            previous_delay, previous_interval = previous_timer
            if previous_delay > 0:
                signal.setitimer(
                    signal.ITIMER_REAL,
                    max(0.001, previous_delay - elapsed),
                    previous_interval,
                )

    # -----------------------------------------------------------------------
    # Observability
    # -----------------------------------------------------------------------

    def _emit(
        self,
        ctx: RunContext,
        tool_id: str,
        args: dict[str, Any],
        result: ToolResult,
        *,
        spec: ToolSpec | None = None,
        decision: Any | None = None,
        contract_status: dict[str, Any] | None = None,
    ) -> None:
        logger.debug(
            "kernel.tool %s success=%s latency_ms=%.1f trace=%s",
            tool_id,
            result.success,
            result.latency_ms,
            ctx.trace_id,
        )

        # Best-effort metrics hook owned by the kernel. Serve registers the
        # Prometheus implementation without making this layer import upward.
        if result.success:
            status_label = "success"
        elif result.error_code in {
            ToolErrorCode.PERMISSION_DENIED,
            ToolErrorCode.NOT_FOUND,
        }:
            status_label = "rejected"
        else:
            status_label = "failed"
        record_tool_call(tool_id, status_label)
        if self._event_log is not None:
            try:
                approval_required = decision is not None and (
                    decision.action == PolicyAction.REQUIRE_APPROVAL
                )
                if decision is None:
                    approval_outcome = "not_evaluated"
                elif decision.action == PolicyAction.ALLOW:
                    approval_outcome = "not_required"
                elif decision.action == PolicyAction.REQUIRE_APPROVAL:
                    approval_outcome = "required"
                else:
                    approval_outcome = "denied"

                if result.success:
                    status = "success"
                    result_payload: dict[str, Any] = dict(result.data)
                    result_status = "success"
                elif approval_required:
                    status = "approval_required"
                    result_payload = {
                        "error": result.error_message,
                        "error_code": result.error_code.value if result.error_code else "",
                    }
                    result_status = "approval_required"
                elif decision is not None and decision.action == PolicyAction.DENY:
                    status = "denied"
                    result_payload = {
                        "error": result.error_message,
                        "error_code": result.error_code.value if result.error_code else "",
                    }
                    result_status = "denied"
                else:
                    status = "failed"
                    result_payload = {
                        "error": result.error_message,
                        "error_code": result.error_code.value if result.error_code else "",
                    }
                    result_status = "failed"

                metadata = dict(spec.metadata) if spec is not None else {}
                if contract_status is None and spec is not None:
                    contract_status = self._contract_status(tool_id, spec)
                contract_status = contract_status or {}
                transport_mode = metadata.get("transport_mode", "direct")
                retry_count = result.retries
                if result.success and isinstance(result.data, dict):
                    transport_mode = str(result.data.get("transport_mode") or transport_mode)
                    retry_count = int(result.data.get("retries", retry_count) or 0)

                metadata.update(
                    {
                        "adapter_kind": metadata.get("adapter_kind", "kernel"),
                        "side_effect_level": metadata.get(
                            "side_effect_level",
                            spec.safety_class.value if spec is not None else "unknown",
                        ),
                        "approval_required": approval_required,
                        "approval_outcome": approval_outcome,
                        "request_id": ctx.run_id,
                        "trace_id": ctx.trace_id,
                        "workflow_or_app": metadata.get("workflow_or_app", tool_id),
                        "transport_mode": transport_mode,
                        "retry_count": retry_count,
                        "result_status": result_status,
                        "span_id": result.span_id,
                        "success": result.success,
                        "tool_contract_fingerprint": contract_status.get("current_fingerprint", ""),
                        "tool_contract_registered_fingerprint": contract_status.get(
                            "registered_fingerprint", ""
                        ),
                        "tool_contract_status": contract_status.get("status", "unknown"),
                        "tool_contract_enforcement": contract_status.get(
                            "mode", self._contract_enforcement
                        ),
                        "tool_contract_mismatch": bool(contract_status.get("mismatch", False)),
                        "tool_contract_startup_status": contract_status.get(
                            "startup_status", "unknown"
                        ),
                        "tool_contract_startup_mismatch": bool(
                            contract_status.get("startup_mismatch", False)
                        ),
                        "tool_contract_baseline_status": contract_status.get(
                            "baseline_status", "unchecked"
                        ),
                        "tool_contract_baseline_mismatch": bool(
                            contract_status.get("baseline_mismatch", False)
                        ),
                        "tool_contract_baseline_unapproved": bool(
                            contract_status.get("baseline_unapproved", False)
                        ),
                        "tool_contract_approved_fingerprint": contract_status.get(
                            "approved_fingerprint", ""
                        ),
                        "tool_contract_approved_by": contract_status.get("approved_by", ""),
                        "tool_contract_approved_at": contract_status.get("approved_at", ""),
                    }
                )
                metadata.update(ctx.agent_identity_audit_metadata())
                self._event_log.log_tool_call(
                    session_id=ctx.session_id,
                    tool_name=tool_id,
                    tool_args_json=json.dumps(args, default=str),
                    tool_result_json=json.dumps(result_payload, default=str),
                    status=status,
                    latency_ms=int(result.latency_ms),
                    trace_id=ctx.trace_id,
                    metadata=metadata,
                )
            except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass
