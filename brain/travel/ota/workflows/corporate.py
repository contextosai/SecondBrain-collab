"""Corporate (myBiz-style) extension workflow."""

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
        lob=TravelLob.CORPORATE,
        stage=stage,
        action=action,
        query=query,
        trip_spec=trip_spec,
        adapter=adapter,
        approval_gate=approval_gate,
        confirmed=confirmed,
    )
    result.follow_up_questions = [
        "Do you need policy-compliant only inventory?",
        "Should GST invoice and cost-center tags be mandatory?",
    ]
    return result
