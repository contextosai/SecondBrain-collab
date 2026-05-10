"""Flights workflow across shopping, booking, and post-booking stages."""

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
        lob=TravelLob.FLIGHTS,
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
            "Do you want reschedule, cancellation, or refund tracking?",
            "Policy unknown; requires provider confirmation if fare rules are missing.",
            "For web check-in or baggage add-ons, share your airline and booking reference.",
        ]
    return result
