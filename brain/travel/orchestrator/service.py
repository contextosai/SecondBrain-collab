"""Travel orchestration service for semantic composition layer."""

from __future__ import annotations

import uuid
from typing import Any

from brain.travel.action_gateway import ActionGateway
from brain.travel.intent_catalog import get_travel_intent
from brain.travel.orchestrator.schemas import (
    OrchestratorExecutionReport,
    OrchestratorStep,
    TravelCompositionPlan,
)


class TravelOrchestratorService:
    """Builds and executes intent-aware tool plans with lightweight guardrails."""

    def __init__(self):
        self.gateway = ActionGateway()

    def plan(
        self,
        *,
        intent_id: str,
        context_pack: dict[str, Any],
        content_bundle: dict[str, Any],
    ) -> TravelCompositionPlan:
        intent = get_travel_intent(intent_id)
        plan_id = f"tplan_{uuid.uuid4().hex[:12]}"
        steps: list[OrchestratorStep] = []
        base_inputs = {
            "intent": intent.intent_id,
            "required_slots": list(intent.required_slots),
            "context_confidence": float(context_pack.get("quality", {}).get("confidence", 0.0)),
            "content_confidence": float(content_bundle.get("confidence", 0.0)),
        }
        for idx, tool_name in enumerate(intent.recommended_tools, start=1):
            side_effecting = tool_name in {"travel_book"}
            steps.append(
                OrchestratorStep(
                    step_id=f"s{idx}",
                    title=f"{intent.title}: {tool_name}",
                    tool_name=tool_name,
                    read_only=not side_effecting,
                    side_effecting=side_effecting,
                    requires_confirmation=side_effecting,
                    inputs=dict(base_inputs),
                )
            )

        if not steps:
            steps.append(
                OrchestratorStep(
                    step_id="s1",
                    title=f"{intent.title}: clarify",
                    tool_name="travel_answer_query",
                    read_only=True,
                    side_effecting=False,
                    requires_confirmation=False,
                    inputs=dict(base_inputs),
                )
            )
        assumptions = [
            "LLM proposes tool sequence; execution policy gates side effects.",
            "Plan is deterministic from intent catalog and current context quality.",
        ]
        return TravelCompositionPlan(
            plan_id=plan_id, intent_id=intent.intent_id, steps=steps, assumptions=assumptions
        )

    def execute(
        self,
        *,
        plan: TravelCompositionPlan,
        allow_side_effects: bool = False,
        confirmed_actions: set[str] | None = None,
    ) -> OrchestratorExecutionReport:
        allowed = set(confirmed_actions or set())
        executed_steps: list[dict[str, Any]] = []
        blocked_steps: list[dict[str, Any]] = []

        for step in plan.steps:
            if step.side_effecting:
                confirmed = allow_side_effects and (step.tool_name in allowed)
                decision = self.gateway.evaluate(step.tool_name, {}, confirmed=confirmed)
                if decision.decision != "allow":
                    blocked_steps.append(
                        {
                            "step_id": step.step_id,
                            "tool_name": step.tool_name,
                            "decision": decision.to_dict(),
                        }
                    )
                    continue
            executed_steps.append(
                {
                    "step_id": step.step_id,
                    "tool_name": step.tool_name,
                    "status": "planned",
                }
            )

        status = "completed" if not blocked_steps else "blocked"
        return OrchestratorExecutionReport(
            plan_id=plan.plan_id,
            status=status,
            executed_steps=executed_steps,
            blocked_steps=blocked_steps,
        )
