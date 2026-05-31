"""ToolExecutor — governed, traced, retrying tool execution.

The ToolExecutor is the kernel's single choke-point for tool calls. The pipeline
runs in TWO phases so that no *deterministic* denial ever takes a visible
reservation, runs heavy setup, or blocks a concurrent valid call:

  Phase 1 — pure denial checks (claim nothing, reserve nothing, no setup; a
  denial here holds nothing and blocks nobody):
    1. Registry lookup (spec must exist)            — pure
    2. Contract / policy evaluation                 — pure
    3. Budget gate (READ-ONLY)                       — exhausted ⇒ nothing runs
    4. Availability check (check_fn)                 — no claim ⇒ holds no slot
    5. Locate callable                              — no claim ⇒ holds no slot
    6. Pre-hook before() (validate/transform args)  — cancel ⇒ deny
    7. Pre-hook check() (read-only admission test)  — at capacity ⇒ deny
    8. Blast-radius read-only check                 — over cap ⇒ deny

  Phase 2 — atomic reservations + heavy setup (the call will execute modulo an
  atomic-race loss; each reservation releases on a later failure):
    9.  Budget claim (ATOMIC)                        — lost race ⇒ deny
    10. Sandbox resolution (heavy factory)           — unavailable ⇒ refund (no reservation held)
    11. Pre-hook commit() (ATOMIC admission reserve) — lost race ⇒ refund + rollback
    12. Blast-radius RESERVE (enforce, ATOMIC)       — lost race ⇒ refund + rollback
    13. Prior-value capture                         — only for calls that will run
    8'. Execute (timeout + retry); commit/release the reservation on the result
    9'. Emit structured log / trace; return ToolResult

The split is the key invariant: every denial a *single* call can determine on
its own (exhausted budget, unavailable tool, cancelled pre-hook, rate limit at
capacity, blast cap already reached) is evaluated in Phase 1 using only
read-only/pure operations — so a doomed call neither reserves a blast slot, nor
spins up a sandbox, nor increments a rate-limit counter, and therefore cannot
block a concurrent valid call. The Phase-1 blast check counts only *committed*
cap usage (it ignores another in-flight call's provisional PLANNED reservation,
which may never commit). Phase 2 then takes the atomic reservations and runs the
heavy setup; the only denials left there are concurrent-race losses, each of
which refunds/releases what it took. Reservation ORDER in Phase 2 matters: the
sandbox factory runs first (right after the budget claim) and the admission
commit + blast reserve are taken LAST, immediately before capture/execute — so
no blast/admission reservation is ever held across the (heavy, can-fail) sandbox
factory, where a doomed call could otherwise block a concurrent valid one.
``before()`` must precede the blast check because the cap reads the final
post-hook args; a stateful admission hook splits into ``check()`` (Phase 1,
read-only, may deny at capacity) and ``commit()`` (Phase 2, fast atomic reserve)
with ``rollback`` as the release. The one documented residual concerns the
*budget* claim alone: because it guards the heavy setup it is held from step 9
across sandbox/capture, so a Phase-2 denial refunds it but a concurrent call
racing that window may see a transient BUDGET_EXCEEDED — the irreducible cost of
keeping sandbox/capture off the budget-race loser's path.
"""

from __future__ import annotations

import json
import logging
import signal
import threading
import time
from typing import Any, Callable, Literal

from brain.kernel.compensation import PLAYBOOK, CompensationDispatcher, verdict_for
from brain.kernel.contracts import (
    MutationState,
    SafetyClass,
    ToolErrorCode,
    ToolResult,
    ToolSpec,
)
from brain.kernel.hook_registry import HookRegistry, get_hook_registry
from brain.kernel.reversibility import (
    MutationStore,
    NullCapturer,
    PriorValueCapturer,
    bind_mutation_ref,
    check_blast_radius,
    debit_irreversibility,
)
from brain.kernel.metrics import record_tool_call
from brain.kernel.run_context import RunContext, SafetyMode
from brain.kernel.sandbox import (
    Sandbox,
    SandboxablePreference,
    SandboxProfile,
    SandboxResult,
    SandboxUnavailable,
    get_platform_sandbox,
)
from brain.kernel.tooling.permissions import PolicyAction, PolicyDecision, ToolPolicy
from brain.kernel.tooling.registry import ToolRegistry
from brain.runtime.tool_contract_baselines import (
    ToolContractBaselineStore,
    ToolContractSnapshot,
)

logger = logging.getLogger(__name__)


class _ToolExecutionTimeout(TimeoutError):
    """Raised internally when a tool call exceeds its declared timeout."""


# Sentinel returned by ``_resolve_sandbox`` when sandbox_preference=REQUIRE
# but no platform sandbox is available. Caller surfaces UNAVAILABLE.
_SANDBOX_REQUIRED_UNAVAILABLE = object()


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
        sandbox_factory: Callable[[SandboxablePreference], Sandbox] | None = None,
        mutation_store: MutationStore | None = None,
        reversibility: Literal["off", "observe", "enforce"] = "off",
        prior_value_capturer: PriorValueCapturer | None = None,
        compensation_dispatcher: "CompensationDispatcher | None" = None,
    ) -> None:
        if contract_enforcement not in {"off", "observe", "enforce"}:
            raise ValueError("contract_enforcement must be one of: off, observe, enforce")
        if reversibility not in {"off", "observe", "enforce"}:
            raise ValueError("reversibility must be one of: off, observe, enforce")
        self._registry = registry
        self._policy = policy or ToolPolicy.normal()
        self._event_log = event_log
        self._hooks = hook_registry or get_hook_registry()
        self._contract_enforcement = contract_enforcement
        self._contract_baseline_store = contract_baseline_store
        self._contract_baseline_surface = contract_baseline_surface
        # Wave 4C — sandbox factory (lazy; only invoked when a tool
        # actually needs containment). Override injection makes the
        # integration tests deterministic without touching the
        # global ``get_platform_sandbox`` function.
        self._sandbox_factory = sandbox_factory or get_platform_sandbox
        # Reversibility tracking. Default "off" = byte-identical to
        # pre-Wave-5 behaviour. "observe" binds + records MutationRefs and
        # debits the irreversibility budget; "enforce" additionally applies
        # blast-radius caps at claim time and stamps an escalation flag when
        # the irreversibility budget is crossed (never auto-reverses — that is
        # the Recovery Loop).
        self._reversibility = reversibility
        self._mutation_store = mutation_store
        self._prior_value_capturer = prior_value_capturer or NullCapturer()
        # Optional typed-verdict recording. When set, a failed
        # ToolResult gets its failure verdict + recommended compensation
        # stamped into the audit emit (observe-only — the executor never
        # auto-executes a compensation; callers/the Recovery Loop drive that).
        self._compensation_dispatcher = compensation_dispatcher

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

        # ── 3. Budget gate (READ-ONLY) — reject an already-exhausted tool-call
        # budget before any side effect. Non-mutating, so it never holds a slot;
        # the *atomic* claim is at step 9. This stops the deterministic
        # exhausted-budget case (max reached) from running anything impure.
        if ctx.budget.remaining_tool_calls() <= 0:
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

        # ── 4. Availability check — runs WITHOUT claiming budget, so an
        # unavailable tool never holds a slot a concurrent valid tool needs.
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

        # ── 5. Locate callable (no budget claimed yet) ────────────────────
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

        captured_prior_value = ""
        reservation_id = ""
        # Pre-hooks whose before() completed — candidates for the read-only
        # admission check (step 7) and the atomic commit (step 11).
        ran_pre_hooks: list[Any] = []

        # Pre-execution pipeline — TWO phases so that no *deterministic* denial
        # ever takes a visible reservation, runs heavy setup, or blocks a
        # concurrent valid call:
        #
        #   Phase 1 — pure denial checks (no claim, no reservation, no setup; a
        #   denial here holds nothing and blocks nobody):
        #     3  budget read-only gate   — exhausted ⇒ deny       (done above)
        #     4  availability            — unavailable ⇒ deny     (done above)
        #     5  locate callable         — missing ⇒ deny         (done above)
        #     6  pre-hook before()       — validate/transform; cancel ⇒ deny
        #     7  pre-hook check()        — read-only admission (e.g. rate limit
        #                                  at capacity) ⇒ deny
        #     8  blast-radius read check — deterministic over-cap ⇒ deny
        #
        #   Phase 2 — atomic reservations + heavy setup (the call will execute
        #   modulo an atomic-race loss; every reservation releases on a later
        #   failure, with no parking/heavy step between the reservations):
        #     9  budget claim (ATOMIC)   — race ⇒ deny
        #     10 blast-radius RESERVE    — race ⇒ refund budget
        #     11 pre-hook commit()       — ATOMIC admission; race ⇒ refund + release
        #     12 sandbox resolution      — required-unavailable ⇒ refund + release + rollback
        #     13 prior-value capture     — only for calls that will run
        #     8  execute
        #
        # The budget claim is the one reservation held across heavy setup (it
        # guards sandbox/capture, which must not run for a budget-race loser);
        # its sole residual is a bounded transient hold, released on any Phase-2
        # denial. Stateful admission (rate limit) splits into a read-only
        # check() in Phase 1 and an atomic commit() in Phase 2, so a call denied
        # at capacity never reserves anything, runs no sandbox, and never blocks
        # a concurrent valid call. commit() must be a fast atomic reserve.

        # ── 6. Pre-hook before() — validate + transform args only. Pure w.r.t.
        # shared admission state; a cancel holds nothing (no claim taken yet).
        for pre in self._hooks.pre_hooks_for(tool_id):
            try:
                override = pre.before(spec, args, ctx)
                if override is not None:
                    args = override
                ran_pre_hooks.append(pre)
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

        # ── 7. Pre-hook check() — read-only admission test on the finalized
        # args. A stateful hook (e.g. RateLimitHook) reports "at capacity" HERE,
        # before any reservation or sandbox setup, so an over-capacity call holds
        # nothing and never reaches the heavy/visible steps (this is what keeps a
        # doomed call from spinning up a sandbox or holding a blast reservation).
        for pre in ran_pre_hooks:
            check = getattr(pre, "check", None)
            if check is None:
                continue
            try:
                check(spec, args, ctx)
            except Exception as hook_exc:  # noqa: BLE001
                latency = (time.perf_counter() - start) * 1000
                result = ToolResult.error(
                    tool_id=tool_id,
                    code=ToolErrorCode.PERMISSION_DENIED,
                    message=f"Pre-hook admission denied: {hook_exc}",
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

        # ── 8. Blast-radius read-only check — a deterministic over-cap (enough
        # already *committed* this run; check_blast_radius ignores another call's
        # provisional PLANNED holds) denies here, holding nothing, before the
        # atomic reserve at step 12.
        if self._reversibility == "enforce" and self._mutation_store is not None:
            blast_denial = check_blast_radius(spec, args, ctx, self._mutation_store)
            if blast_denial is not None:
                latency = (time.perf_counter() - start) * 1000
                result = ToolResult.error(
                    tool_id=tool_id,
                    code=ToolErrorCode.BUDGET_EXCEEDED,
                    message=blast_denial,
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

        # ── 9. Budget claim (ATOMIC) — first Phase-2 reservation; guards the
        # heavy setup below, so a budget-race loser runs no sandbox / capture.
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

        # ── 10. Sandbox resolution — heavy setup (factory invocation). Runs
        # right after the budget claim (so a budget-race loser never spins one
        # up) but BEFORE any blast/admission reservation, so a required-but-
        # unavailable sandbox — or a slow factory — holds no reservation a
        # concurrent valid call needs; it only refunds the budget claim.
        sandbox_decision = self._resolve_sandbox(spec, ctx)
        if sandbox_decision is _SANDBOX_REQUIRED_UNAVAILABLE:
            ctx.budget.release_tool_call()
            latency = (time.perf_counter() - start) * 1000
            result = ToolResult.error(
                tool_id=tool_id,
                code=ToolErrorCode.UNAVAILABLE,
                message=(
                    f"Tool {tool_id!r} sandbox_preference=REQUIRE but no platform "
                    f"sandbox is available on this host."
                ),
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

        # ── 11. Pre-hook commit() — ATOMIC admission reserve. Step 7 already
        # rejected deterministic over-limit calls, so this only loses on a
        # genuine concurrent race; a loss refunds the budget claim and rolls back
        # any earlier commit() in this call. Taken AFTER sandbox so no admission
        # reservation is held across the (heavy, can-fail) sandbox factory.
        committed_hooks: list[Any] = []
        for pre in ran_pre_hooks:
            commit = getattr(pre, "commit", None)
            if commit is None:
                continue
            try:
                commit(spec, args, ctx)
                committed_hooks.append(pre)
            except Exception as hook_exc:  # noqa: BLE001
                self._rollback_pre_hooks(committed_hooks, spec, args, ctx)
                ctx.budget.release_tool_call()
                latency = (time.perf_counter() - start) * 1000
                result = ToolResult.error(
                    tool_id=tool_id,
                    code=ToolErrorCode.PERMISSION_DENIED,
                    message=f"Pre-hook admission denied: {hook_exc}",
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

        # ── 12. Blast-radius RESERVE (enforce only) — the LAST reservation,
        # right before capture/execute, so the visible PLANNED row is held only
        # across the execution it accounts for — never across the sandbox factory
        # or any still-can-deny step (which would let a doomed call block a
        # concurrent valid one). ATOMIC check-and-reserve on the finalized args;
        # "" = no caps, an id = reserved, None = lost the concurrent race (the
        # deterministic over-cap was already rejected at step 8). A race loss
        # refunds the budget claim and rolls back the admission commits.
        if self._reversibility == "enforce" and self._mutation_store is not None:
            reservation_id = self._mutation_store.reserve_blast_radius(
                run_id=ctx.run_id, tool_id=tool_id, args=args, spec=spec
            )
            if reservation_id is None:
                self._rollback_pre_hooks(committed_hooks, spec, args, ctx)
                ctx.budget.release_tool_call()
                latency = (time.perf_counter() - start) * 1000
                result = ToolResult.error(
                    tool_id=tool_id,
                    code=ToolErrorCode.BUDGET_EXCEEDED,
                    message=f"blast-radius cap exceeded for {tool_id!r} this run.",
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

        # ── 6c. Prior-value capture — last; snapshot the final target just
        # before the mutation (post-hook args, so a path-redirecting hook can't
        # leave rollback pointing at the wrong target).
        if self._reversibility != "off" and spec.resolved_reversal().requires_prior_value_capture:
            try:
                captured_prior_value = self._prior_value_capturer.capture(tool_id, args)
            except Exception:  # noqa: BLE001  # silent-ok: capture is best-effort
                logger.debug("prior-value capture failed for %s", tool_id, exc_info=True)

        # ── 8. Execute with retry ─────────────────────────────────────────
        max_retries = spec.max_retries
        retries = 0
        last_error: Exception | None = None

        while retries <= max_retries:
            try:
                if sandbox_decision is None:
                    raw = self._call_with_timeout(fn, args, timeout_ms=spec.timeout_ms)
                else:
                    sandbox, sb_profile = sandbox_decision
                    raw = self._call_via_sandbox(
                        sandbox,
                        sb_profile,
                        fn,
                        args,
                        timeout_ms=spec.timeout_ms,
                    )
                data = raw if isinstance(raw, dict) else {"result": raw}
                latency = (time.perf_counter() - start) * 1000
                if latency > spec.timeout_ms:
                    ctx.budget.add_latency(latency)
                    self._release_reservation(reservation_id)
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
                # --- Reversibility binding (commits the blast-radius reservation) ---
                if self._reversibility != "off":
                    self._record_reversibility(
                        ctx, spec, tool_id, args, result, captured_prior_value, reservation_id
                    )
                else:
                    self._release_reservation(reservation_id)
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
                self._release_reservation(reservation_id)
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
        self._release_reservation(reservation_id)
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

    # -----------------------------------------------------------------------
    # Sandbox wiring (Wave 4C)
    # -----------------------------------------------------------------------

    def _resolve_sandbox(
        self,
        spec: ToolSpec,
        ctx: RunContext,
    ) -> "tuple[Sandbox, SandboxProfile] | None | object":
        """Decide whether to wrap *spec* in a sandbox for this call.

        Returns:
            * ``None`` — bypass sandbox (run in-process as before).
            * ``(sandbox, profile)`` — wrap the call.
            * :data:`_SANDBOX_REQUIRED_UNAVAILABLE` sentinel — caller
              must surface :class:`ToolErrorCode.UNAVAILABLE`.

        Decision matrix:
            * preference=FORBID                 → bypass
            * preference=REQUIRE                → wrap (or fail)
            * preference=AUTO + DESTRUCTIVE +
              ctx.safety_mode in {safe,strict}  → wrap
            * preference=AUTO + everything else → bypass
        """
        preference = getattr(spec, "sandbox_preference", SandboxablePreference.AUTO)

        if preference is SandboxablePreference.FORBID:
            return None

        if preference is SandboxablePreference.REQUIRE:
            try:
                sandbox = self._invoke_sandbox_factory(SandboxablePreference.REQUIRE)
            except SandboxUnavailable:
                return _SANDBOX_REQUIRED_UNAVAILABLE
            return sandbox, self._build_sandbox_profile(spec, ctx)

        # AUTO branch — only wrap DESTRUCTIVE tools in safe/strict mode.
        if spec.safety_class is not SafetyClass.DESTRUCTIVE:
            return None
        if ctx.safety_mode not in (SafetyMode.SAFE, SafetyMode.STRICT):
            return None

        sandbox = self._invoke_sandbox_factory(SandboxablePreference.AUTO)
        return sandbox, self._build_sandbox_profile(spec, ctx)

    def _invoke_sandbox_factory(self, preference: SandboxablePreference) -> Sandbox:
        """Call the configured factory with either keyword or positional preference.

        :func:`get_platform_sandbox` is keyword-only; test stubs use
        positional. Try keyword first, fall back to positional so both
        shapes work transparently.
        """
        try:
            return self._sandbox_factory(preference=preference)  # type: ignore[call-arg]
        except TypeError:
            return self._sandbox_factory(preference)  # type: ignore[call-arg]

    def _build_sandbox_profile(self, spec: ToolSpec, ctx: RunContext) -> SandboxProfile:
        """Resolve the tool's ``sandbox_profile_name`` into a concrete profile.

        Falls back to ``workspace_write`` for unknown names so a typo
        in a spec doesn't turn into a runtime crash — the call still
        runs sandboxed, just with the conservative default. Workspace
        is taken from ``ctx.workspace`` if set; otherwise CWD.
        """
        from pathlib import Path

        workspace = Path(ctx.workspace) if ctx.workspace else Path.cwd()
        name = getattr(spec, "sandbox_profile_name", "workspace_write") or "workspace_write"
        if name == "read_only":
            return SandboxProfile.read_only()
        if name == "network_read":
            return SandboxProfile.network_read()
        # Default + "workspace_write" + any unknown name.
        return SandboxProfile.workspace_write(workspace)

    def _call_via_sandbox(
        self,
        sandbox: Sandbox,
        profile: SandboxProfile,
        fn: Callable[..., Any],
        args: dict[str, Any],
        *,
        timeout_ms: int,
    ) -> Any:
        """Run *fn* under *sandbox* and unwrap the :class:`SandboxResult`.

        Translates SandboxResult into the shape ``execute()`` expects:
        success → return the value (or the proc's stdout for command
        sandboxes that don't carry a return value); failure → raise an
        exception with the redacted stderr so the retry / timeout
        branches above handle it consistently with the in-process path.
        """
        # The executor is sync but sandboxes are async; bridge with a
        # short-lived event loop. ``asyncio.run`` would fail if we
        # were already inside a loop — but ToolExecutor.execute is the
        # sync entry point, so by construction we aren't.
        wall_clock_s = max(0.001, timeout_ms / 1000.0)
        # Stamp wall_clock onto a copy of the profile if the caller
        # didn't already set one — otherwise honour the tool's timeout.
        if profile.limits.wall_clock_s is None:
            from brain.kernel.sandbox import ResourceLimits as _RL

            new_limits = _RL(
                cpu_seconds=profile.limits.cpu_seconds,
                memory_mb=profile.limits.memory_mb,
                file_size_mb=profile.limits.file_size_mb,
                open_files=profile.limits.open_files,
                wall_clock_s=wall_clock_s,
            )
            profile = SandboxProfile(
                filesystem=profile.filesystem,
                network=profile.network,
                limits=new_limits,
                name=profile.name,
            )

        result: SandboxResult = self._run_async(
            sandbox.execute_callable(fn, args=(), kwargs=args, profile=profile)
        )

        if result.timed_out:
            raise _ToolExecutionTimeout(
                f"Sandboxed tool execution exceeded wall-clock of {profile.limits.wall_clock_s}s."
            )
        if not result.success:
            stderr_tail = (result.stderr or "").strip().splitlines()[-3:]
            detail = " | ".join(stderr_tail) or f"exit_code={result.exit_code}"
            raise RuntimeError(f"sandboxed execution failed: {detail}")
        # ``return_value`` carries the func's actual output for execute_callable.
        return result.return_value

    @staticmethod
    def _run_async(coro: Any) -> Any:
        """Run *coro* to completion from sync code.

        ``asyncio.run`` raises if there's already a running loop. The
        kernel's ``ToolExecutor.execute`` is the sync entry point and
        is not called from async code today, but be defensive: when a
        running loop is detected, push to a worker thread.
        """
        import asyncio

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is None:
            return asyncio.run(coro)
        # Already inside a running loop — punt to a fresh thread.
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result()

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
    # Reversibility (Survival Layer)
    # -----------------------------------------------------------------------

    def _release_reservation(self, reservation_id: str) -> None:
        """Free a PLANNED blast-radius reservation (no-op if "" or no store).

        Called on every non-committing exit after a reservation was taken, so a
        denied / failed / timed-out call never leaves a slot counted against the
        per-run cap.
        """
        if reservation_id and self._mutation_store is not None:
            try:
                self._mutation_store.release_reservation(reservation_id)
            except Exception:  # noqa: BLE001  # silent-ok: best-effort cleanup
                logger.debug("failed to release reservation %s", reservation_id, exc_info=True)

    def _rollback_pre_hooks(
        self,
        committed_hooks: list[Any],
        spec: ToolSpec,
        args: dict[str, Any],
        ctx: RunContext,
    ) -> None:
        """Release admission reservations taken by ``commit()`` for a denied call.

        Part of the pre-hook check/commit/release contract (see
        :class:`~brain.kernel.hooks.PreToolHook`). When several stateful hooks
        commit in the step-11 loop and a *later* one's ``commit()`` denies the
        call — or the step-12 blast-radius reserve loses its race — the ones that
        already committed must release their reservations so a call that never
        executes leaves no admission side effect — upholding *a call that does not
        execute produces no side effects*.

        A hook opts in by implementing ``rollback(spec, args, ctx)``; hooks
        without it (pure validators, loggers, or admission hooks that did not
        commit) are skipped. Only hooks whose ``commit()`` *succeeded* are passed
        in. Rollback runs in reverse order and is best-effort: a failing rollback
        is logged, never raised, so cleanup of one hook can't strand another.
        """
        for pre in reversed(committed_hooks):
            rollback = getattr(pre, "rollback", None)
            if rollback is None:
                continue
            try:
                rollback(spec, args, ctx)
            except Exception:  # noqa: BLE001  # silent-ok: best-effort cleanup
                logger.debug("pre-hook rollback failed for %s", type(pre).__name__, exc_info=True)

    def _record_reversibility(
        self,
        ctx: RunContext,
        spec: ToolSpec,
        tool_id: str,
        args: dict[str, Any],
        result: ToolResult,
        captured_prior_value: str,
        reservation_id: str = "",
    ) -> None:
        """Bind a MutationRef for a committed call, debit the budget, persist.

        When a blast-radius ``reservation_id`` was taken, the bound mutation
        reuses that id so :meth:`MutationStore.emit` (INSERT OR REPLACE)
        *commits* the PLANNED reservation into a real mutation. If the call
        produced nothing to track, the reservation is released so it doesn't
        count against the cap.

        Fail-soft: a problem here must never break result delivery — the call
        already succeeded. Records the irreversibility escalation signal in the
        result's reserved ``result.data`` key so callers and the event log can
        see it without a behaviour change.
        """
        try:
            mutation = bind_mutation_ref(
                spec,
                tool_id,
                args,
                result,
                ctx,
                prior_value_hash=captured_prior_value,
                mutation_id=reservation_id or None,
            )
            if mutation is None:
                # Successful call with no reversal handle (e.g. a REVERSIBLE spec
                # with no inverse/prior-value). If a blast-radius reservation was
                # taken, COMMIT it as a minimal cap-accounting row so the cap
                # still counts this successful call; otherwise nothing to track.
                if reservation_id and self._mutation_store is not None:
                    self._mutation_store.transition(reservation_id, MutationState.COMMITTED)
                return
            result.mutation_refs.append(mutation)

            value_arg = spec.metadata.get("value_arg")
            value = 1.0
            if value_arg:
                try:
                    value = float(args.get(value_arg, 1.0) or 1.0)
                except (TypeError, ValueError):
                    value = 1.0
            escalate = debit_irreversibility(ctx, spec, value)
            if escalate == "escalate" and isinstance(result.data, dict):
                # Signal only — never auto-block or auto-reverse here.
                result.data.setdefault("__irreversibility_escalate__", True)

            if self._mutation_store is not None:
                # When mutation_id == reservation_id this overwrites the PLANNED
                # reservation row (commit); otherwise it's a fresh record.
                self._mutation_store.emit(mutation, run_id=ctx.run_id)
        except Exception:  # noqa: BLE001  # silent-ok: reversibility must not break delivery
            logger.debug("reversibility binding failed for %s", tool_id, exc_info=True)
            self._release_reservation(reservation_id)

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
                if self._reversibility != "off" and result.mutation_refs:
                    mutation = result.mutation_refs[-1]
                    metadata.update(
                        {
                            "mutation_id": mutation.mutation_id,
                            "reversal_class": mutation.reversal_class.value,
                            "mutation_state": mutation.state.value,
                            "reversal_expires_at": mutation.reversal_expires_at,
                            "irreversibility_escalate": bool(
                                isinstance(result.data, dict)
                                and result.data.get("__irreversibility_escalate__")
                            ),
                        }
                    )
                if self._compensation_dispatcher is not None and not result.success:
                    verdict = verdict_for(result)
                    metadata.update(
                        {
                            "failure_verdict": verdict.value,
                            "recommended_compensation": PLAYBOOK.get(verdict).value
                            if PLAYBOOK.get(verdict) is not None
                            else "fail_fast",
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
            except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass
