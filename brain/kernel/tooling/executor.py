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
from typing import Any, Callable

from brain.kernel.contracts import ToolErrorCode, ToolResult, ToolSpec
from brain.kernel.hook_registry import HookRegistry, get_hook_registry
from brain.kernel.run_context import RunContext
from brain.kernel.tooling.permissions import PolicyAction, ToolPolicy
from brain.kernel.tooling.registry import ToolRegistry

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
    ) -> None:
        self._registry = registry
        self._policy = policy or ToolPolicy.normal()
        self._event_log = event_log
        self._hooks = hook_registry or get_hook_registry()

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

        # ── 2. Policy evaluation ───────────────────────────────────────────
        decision = self._policy.evaluate(spec, ctx.agent_name, args)
        if not decision.allowed:
            if decision.action == PolicyAction.REQUIRE_APPROVAL:
                result = ToolResult.error(
                    tool_id=tool_id,
                    code=ToolErrorCode.PERMISSION_DENIED,
                    message=f"Approval required: {decision.reason}",
                    trace_id=ctx.trace_id,
                    span_id=span_id,
                )
                self._emit(ctx, tool_id, args, result, spec=spec, decision=decision)
                return result
            result = ToolResult.error(
                tool_id=tool_id,
                code=ToolErrorCode.PERMISSION_DENIED,
                message=decision.reason,
                trace_id=ctx.trace_id,
                span_id=span_id,
            )
            self._emit(ctx, tool_id, args, result, spec=spec, decision=decision)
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
            self._emit(ctx, tool_id, args, result, spec=spec, decision=decision)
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
            self._emit(ctx, tool_id, args, result, spec=spec, decision=decision)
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
            self._emit(ctx, tool_id, args, result, spec=spec, decision=decision)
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
                self._emit(ctx, tool_id, args, result, spec=spec, decision=decision)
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
                    self._emit(ctx, tool_id, args, result, spec=spec, decision=decision)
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
                    except Exception:  # noqa: BLE001
                        pass  # Post-hooks must not break result delivery
                self._emit(ctx, tool_id, args, result, spec=spec, decision=decision)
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
                self._emit(ctx, tool_id, args, result, spec=spec, decision=decision)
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
        self._emit(ctx, tool_id, args, result, spec=spec, decision=decision)
        return result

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
    ) -> None:
        logger.debug(
            "kernel.tool %s success=%s latency_ms=%.1f trace=%s",
            tool_id,
            result.success,
            result.latency_ms,
            ctx.trace_id,
        )

        # Bump the Prometheus counter — best-effort, never block tool exec
        # on metrics import or registry mutation. ``status`` collapses the
        # ToolResult outcome into the three buckets the dashboard cares
        # about (success / rejected by policy / failed for any other reason).
        try:
            from brain.serve.metrics import record_tool_call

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
        except Exception:  # noqa: BLE001
            pass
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
                    }
                )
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
            except Exception:  # noqa: BLE001
                pass
