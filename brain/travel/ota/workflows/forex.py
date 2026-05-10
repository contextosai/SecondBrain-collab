"""Forex card and currency workflow."""

from __future__ import annotations

from brain.travel.ota.governance import ApprovalGate
from brain.travel.ota.models import IntentAction, JourneyStage, TravelLob, TripSpec, WorkflowResult
from brain.travel.ota.tool_contracts import SupplierAdapter
from brain.travel.ota.workflows.shared import run_standard_workflow


def run_workflow(
    *,
    stage: JourneyStage,
    action: IntentAction,
    query: str,
    trip_spec: TripSpec,
    adapter: SupplierAdapter,
    approval_gate: ApprovalGate,
    confirmed: bool,
) -> WorkflowResult:
    result = run_standard_workflow(
        lob=TravelLob.FOREX,
        stage=stage,
        action=action,
        query=query,
        trip_spec=trip_spec,
        adapter=adapter,
        approval_gate=approval_gate,
        confirmed=confirmed,
    )
    result.follow_up_questions = [
        "Do you prefer forex card, cash, or a split approach?",
        "Rates are indicative and require provider lock-in confirmation.",
    ]
    return result
