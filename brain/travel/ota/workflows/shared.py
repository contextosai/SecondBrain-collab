"""Shared workflow helpers for OTA LOB modules."""

from __future__ import annotations

from typing import Any

from brain.travel.ota.governance import ApprovalGate, payment_redirect_notice
from brain.travel.ota.models import (
    IntentAction,
    JourneyStage,
    ToolExecution,
    TravelLob,
    TripSpec,
    WorkflowResult,
)
from brain.travel.ota.tool_contracts import SupplierAdapter


def _extract_offers(exec_result: ToolExecution) -> list[dict[str, Any]]:
    offers = exec_result.output_payload.get("offers", [])
    return offers if isinstance(offers, list) else []


def run_standard_workflow(
    *,
    lob: TravelLob,
    stage: JourneyStage,
    action: IntentAction,
    query: str,
    trip_spec: TripSpec,
    adapter: SupplierAdapter,
    approval_gate: ApprovalGate,
    confirmed: bool,
    booking_id: str = "",
    max_results: int = 5,
) -> WorkflowResult:
    if action in {IntentAction.SEARCH, IntentAction.COMPARE, IntentAction.DISCOVER}:
        execution = adapter.search_offers(query, trip_spec, max_results=max_results)
        offers = _extract_offers(execution)
        summary = (
            f"{lob.value.title()} options ready."
            if execution.status == "ok"
            else f"{lob.value.title()} live search unavailable; sharing guidance and handoff."
        )
        return WorkflowResult(
            lob=lob,
            stage=stage,
            action=action,
            offers=offers,
            summary=summary,
            tool_executions=[execution],
            handoff_required=bool(execution.handoff_required),
        )

    if action == IntentAction.BOOK:
        gate = approval_gate.evaluate(
            tool_name=f"book_{lob.value}",
            action=action,
            confirmed=confirmed,
            payload={"goal_id": f"{lob.value}_goal", "plan_id": "ota_plan"},
        )
        if not gate["allowed"]:
            return WorkflowResult(
                lob=lob,
                stage=stage,
                action=action,
                summary=f"{lob.value.title()} booking needs explicit confirmation.",
                tool_executions=[],
                requires_approval=True,
                approval_message=gate["reason"],
                side_effect_response={"policy_gate": gate},
            )
        execution = adapter.book_offer("best_offer", trip_spec)
        if execution.status == "ok":
            execution.output_payload.setdefault("note", payment_redirect_notice())
        side_effect_payload = dict(execution.output_payload)
        side_effect_payload["policy_gate"] = gate
        return WorkflowResult(
            lob=lob,
            stage=stage,
            action=action,
            summary=f"{lob.value.title()} booking flow prepared.",
            tool_executions=[execution],
            side_effect_response=side_effect_payload,
            handoff_required=bool(execution.handoff_required),
        )

    if action == IntentAction.CHANGE:
        gate = approval_gate.evaluate(
            tool_name=f"change_{lob.value}",
            action=action,
            confirmed=confirmed,
            payload={"goal_id": f"{lob.value}_goal", "plan_id": booking_id or "existing_booking"},
        )
        if not gate["allowed"]:
            return WorkflowResult(
                lob=lob,
                stage=stage,
                action=action,
                summary=f"{lob.value.title()} change needs explicit confirmation.",
                requires_approval=True,
                approval_message=gate["reason"],
                side_effect_response={"policy_gate": gate},
            )
        execution = adapter.change_booking(booking_id or "existing_booking", {"query": query})
        side_effect_payload = dict(execution.output_payload)
        side_effect_payload["policy_gate"] = gate
        return WorkflowResult(
            lob=lob,
            stage=stage,
            action=action,
            summary=f"{lob.value.title()} modification initiated.",
            tool_executions=[execution],
            side_effect_response=side_effect_payload,
            handoff_required=bool(execution.handoff_required),
        )

    if action == IntentAction.CANCEL:
        gate = approval_gate.evaluate(
            tool_name=f"cancel_{lob.value}",
            action=action,
            confirmed=confirmed,
            payload={"goal_id": f"{lob.value}_goal", "plan_id": booking_id or "existing_booking"},
        )
        if not gate["allowed"]:
            return WorkflowResult(
                lob=lob,
                stage=stage,
                action=action,
                summary=f"{lob.value.title()} cancellation needs explicit confirmation.",
                requires_approval=True,
                approval_message=gate["reason"],
                side_effect_response={"policy_gate": gate},
            )
        execution = adapter.cancel_booking(booking_id or "existing_booking")
        side_effect_payload = dict(execution.output_payload)
        side_effect_payload["policy_gate"] = gate
        return WorkflowResult(
            lob=lob,
            stage=stage,
            action=action,
            summary=f"{lob.value.title()} cancellation requested.",
            tool_executions=[execution],
            side_effect_response=side_effect_payload,
            handoff_required=bool(execution.handoff_required),
        )

    execution = adapter.booking_status(booking_id or "existing_booking")
    return WorkflowResult(
        lob=lob,
        stage=stage,
        action=IntentAction.STATUS,
        summary=f"{lob.value.title()} status prepared.",
        tool_executions=[execution],
        side_effect_response=execution.output_payload,
        handoff_required=bool(execution.handoff_required),
    )
