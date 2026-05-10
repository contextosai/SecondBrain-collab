"""Hotels/Villas/Homestays workflow."""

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
        lob=TravelLob.HOTELS,
        stage=stage,
        action=action,
        query=query,
        trip_spec=trip_spec,
        adapter=adapter,
        approval_gate=approval_gate,
        confirmed=confirmed,
    )
    if (
        stage in {JourneyStage.POST_BOOKING, JourneyStage.SUPPORT}
        and not result.follow_up_questions
    ):
        result.follow_up_questions = [
            "Do you want date modification, cancellation, or refund status?",
            "Special requests can be forwarded but final confirmation depends on the property.",
        ]
    return result
