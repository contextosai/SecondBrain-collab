"""Post-hoc Recovery Loop for invalidated assumptions (Survival Layer).

Track A binds a typed :class:`~brain.kernel.contracts.MutationRef` at commit,
recording the ``assumption_refs`` that justified the action. Track B-1 built the
dispatcher and the reversal-token guard. This module closes the loop: when an
observation contradicts one of those assumptions, the Recovery Loop runs an
*in-window* compensation for the affected mutation(s).

Trigger model (resolved): the loop subscribes to the in-process
:class:`~brain.kernel.events.EventBus` and reacts to
:class:`~brain.kernel.events.AssumptionInvalidated`. The bus is synchronous, so
``handle`` runs inline on emit — deterministic and easy to test.

The defining safety property is the **approval-mode separation** from the
ContextOS reversibility design: *a reversal does not inherit the original
action's approval mode.* A refund may have been auto-executed, but reversing it
can require human review. So the loop only auto-fires a compensation when the
mutation's :class:`~brain.kernel.contracts.RecoveryApprovalMode` is ``AUTO``;
``HUMAN`` / ``DUAL_CONTROL`` are **escalated, never auto-run**. The default
resolver returns ``HUMAN`` — safe by default: escalate unless explicitly told a
reversal is auto-safe.

Reversals themselves still go through the Track B-1 reversal-token guard
(:meth:`~brain.kernel.compensation.CompensationDispatcher.issue_reversal`), so a
mutation with no in-window token can never be reversed here either.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

from brain.kernel.compensation import CompensationDispatcher
from brain.kernel.contracts import MutationRef, RecoveryApprovalMode
from brain.kernel.events import AssumptionInvalidated, EventBus
from brain.kernel.reversibility import MutationStore
from brain.kernel.run_context import RunContext

logger = logging.getLogger(__name__)

__all__ = [
    "RecoveryLoop",
    "RecoveryOutcome",
    "RecoveryDisposition",
    "registry_approval_resolver",
]

RecoveryDisposition = Literal["reversed", "escalated", "refused", "failed", "no_match"]

# A resolver answers "how must a reversal of this mutation be approved?".
ApprovalResolver = Callable[[MutationRef], RecoveryApprovalMode]
# A runner actually performs the compensation for a mutation; returns success.
ReversalRunner = Callable[[MutationRef], bool]


@dataclass(frozen=True)
class RecoveryOutcome:
    """The result of attempting recovery for one affected mutation."""

    mutation_id: str
    assumption_ref: str
    disposition: RecoveryDisposition
    approval_mode: RecoveryApprovalMode = RecoveryApprovalMode.HUMAN
    record_id: str = ""
    detail: str = ""


def _default_resolver(_mutation: MutationRef) -> RecoveryApprovalMode:
    """Safe default: escalate every reversal to a human unless told otherwise."""
    return RecoveryApprovalMode.HUMAN


def registry_approval_resolver(registry: Any) -> ApprovalResolver:
    """Build a resolver that reads ``recovery_approval_mode`` off the tool's spec.

    Looks the mutation's ``tool_id`` up in *registry* and returns
    ``spec.resolved_reversal().recovery_approval_mode``. Falls back to ``HUMAN``
    when the tool is unknown — an unrecognised tool is never auto-reversed.
    """

    def _resolve(mutation: MutationRef) -> RecoveryApprovalMode:
        spec = registry.get(mutation.tool_id)
        if spec is None:
            return RecoveryApprovalMode.HUMAN
        return spec.resolved_reversal().recovery_approval_mode

    return _resolve


@dataclass
class RecoveryLoop:
    """Subscribe to assumption-invalidation and run in-window compensations.

    Construct with the Track-A :class:`MutationStore` and the Track-B-1
    :class:`CompensationDispatcher`. Provide a ``reversal_runner`` to actually
    perform compensations (typically a closure that runs the mutation's
    ``reversal_capability`` through a governed :class:`ToolExecutor`); without
    one, AUTO-mode mutations are escalated rather than executed. Provide a
    ``decision_store`` to record reversal/escalation decisions linked back to
    the original mutation.
    """

    mutation_store: MutationStore
    dispatcher: CompensationDispatcher
    reversal_runner: ReversalRunner | None = None
    approval_resolver: ApprovalResolver = field(default=_default_resolver)
    decision_store: Any = None
    event_log: Any = None
    vault_path: Any = None
    actor_id: str = "recovery_loop"

    # ------------------------------------------------------------------
    # Wiring
    # ------------------------------------------------------------------

    def subscribe(self, bus: EventBus) -> Any:
        """Attach to *bus*; returns the :class:`Subscription` (call ``cancel()``)."""
        return bus.subscribe(self._on_event, event_types=(AssumptionInvalidated,))

    def _on_event(self, event: AssumptionInvalidated) -> None:
        self.handle(
            run_id=event.run_id,
            assumption_ref=event.assumption_ref,
            subject_ref=event.subject_ref,
            reason=event.reason,
        )

    # ------------------------------------------------------------------
    # Core
    # ------------------------------------------------------------------

    def handle(
        self,
        *,
        run_id: str,
        assumption_ref: str,
        subject_ref: str = "",
        reason: str = "",
    ) -> list[RecoveryOutcome]:
        """Recover every in-window mutation justified by *assumption_ref*.

        Returns one :class:`RecoveryOutcome` per affected mutation (empty when
        none match — the common, no-op case).
        """
        affected = [
            m
            for m in self.mutation_store.query(run_id=run_id, in_window=True)
            if assumption_ref in m.assumption_refs
        ]
        if not affected:
            return []

        ctx = RunContext(run_id=run_id)
        outcomes: list[RecoveryOutcome] = []
        for mutation in affected:
            outcomes.append(self._recover_one(ctx, mutation, assumption_ref, subject_ref, reason))
        return outcomes

    def _recover_one(
        self,
        ctx: RunContext,
        mutation: MutationRef,
        assumption_ref: str,
        subject_ref: str,
        reason: str,
    ) -> RecoveryOutcome:
        try:
            mode = self.approval_resolver(mutation)
        except Exception:  # noqa: BLE001  # a buggy resolver must not skip the safe path
            logger.debug("approval resolver raised for %s", mutation.mutation_id, exc_info=True)
            mode = RecoveryApprovalMode.HUMAN

        # Separation of concerns: a reversal runs under its *own* approval mode,
        # never the original action's. Only AUTO auto-fires.
        if mode is not RecoveryApprovalMode.AUTO or self.reversal_runner is None:
            detail = (
                f"reversal requires {mode.value} approval; queued for human review"
                if mode is not RecoveryApprovalMode.AUTO
                else "auto-reversal requested but no reversal runner is wired"
            )
            record_id = self._emit_decision(
                ctx,
                mutation,
                assumption_ref=assumption_ref,
                reason=reason,
                reversed_ok=False,
                escalated=True,
                detail=detail,
            )
            return RecoveryOutcome(
                mutation_id=mutation.mutation_id,
                assumption_ref=assumption_ref,
                disposition="escalated",
                approval_mode=mode,
                record_id=record_id,
                detail=detail,
            )

        # AUTO — run the guarded reversal through the dispatcher (token guard +
        # COMMITTED → COMPENSATING → COMPENSATED/COMPENSATION_FAILED transitions).
        outcome = self.dispatcher.issue_reversal(
            ctx,
            call_id=mutation.original_call_id,
            reversal_executor=self.reversal_runner,
        )
        disposition: RecoveryDisposition
        if outcome.kind == "reversed":
            disposition = "reversed"
        elif outcome.kind == "reversal_refused":
            disposition = "refused"
        elif outcome.kind == "escalated":
            # The dispatcher couldn't determine the outcome (e.g. a concurrent
            # reversal still in flight past the wait). That is an escalation, NOT
            # a failed reversal — record it as such so the audit doesn't claim a
            # reversal failed when it may yet succeed.
            disposition = "escalated"
        else:
            disposition = "failed"

        record_id = self._emit_decision(
            ctx,
            mutation,
            assumption_ref=assumption_ref,
            reason=reason,
            reversed_ok=(disposition == "reversed"),
            escalated=(disposition == "escalated"),
            detail=outcome.detail,
        )
        return RecoveryOutcome(
            mutation_id=mutation.mutation_id,
            assumption_ref=assumption_ref,
            disposition=disposition,
            approval_mode=mode,
            record_id=record_id,
            detail=outcome.detail,
        )

    # ------------------------------------------------------------------
    # Audit
    # ------------------------------------------------------------------

    def _emit_decision(
        self,
        ctx: RunContext,
        mutation: MutationRef,
        *,
        assumption_ref: str,
        reason: str,
        reversed_ok: bool,
        escalated: bool,
        detail: str,
    ) -> str:
        """Emit a reversal / escalation DecisionRecord linked to the mutation."""
        if self.decision_store is None:
            return ""
        # Imported lazily so the kernel module graph doesn't always pull the
        # decisions package; the loop is fully usable without an emitter.
        from brain.decisions.record import (
            DecisionActorType,
            DecisionStatus,
            RuntimeDecisionRecord,
        )

        if escalated:
            decision_key = "kernel.recovery.escalation"
            status = DecisionStatus.ESCALATED
            strategy = "escalate_reversal_to_human"
        else:
            decision_key = "kernel.recovery.reversal"
            status = DecisionStatus.DECIDED if reversed_ok else DecisionStatus.ESCALATED
            strategy = "compensate_via_reversal" if reversed_ok else "reversal_failed"

        record = RuntimeDecisionRecord(
            decision_key=decision_key,
            status=status,
            actor_type=DecisionActorType.SYSTEM,
            actor_id=self.actor_id,
            intent_ref=f"assumption invalidated: {assumption_ref}",
            strategy=strategy,
            subject_ids=[mutation.subject_ref] if mutation.subject_ref else [],
            reverses_call_id=mutation.original_call_id,
            reverses_mutation_ref=mutation.mutation_id,
            assumption_refs=[assumption_ref],
            rationale={"reason": reason or "assumption no longer holds", "detail": detail},
            confidence=1.0,
            lineage={"run_id": ctx.run_id, "mutation_id": mutation.mutation_id},
        )
        try:
            return self.decision_store.emit(
                record, event_log=self.event_log, vault_path=self.vault_path
            )
        except Exception:  # noqa: BLE001  # audit emit is best-effort, never blocks recovery
            logger.debug("failed to emit recovery decision", exc_info=True)
            return ""
