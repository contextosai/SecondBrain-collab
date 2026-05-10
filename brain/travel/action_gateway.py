"""Risk-tiered action gateway for travel tool execution."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ActionDecision:
    action: str
    tier: str
    decision: str
    requires_confirmation: bool = False
    reason: str = ""
    checks: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "tier": self.tier,
            "decision": self.decision,
            "requires_confirmation": self.requires_confirmation,
            "reason": self.reason,
            "checks": list(self.checks),
        }


class ActionGateway:
    """Policy guardrail that decides if a tool action may execute."""

    READ_ONLY_ACTIONS = {
        "travel_list_goals",
        "travel_get_goal",
        "travel_list_preferences",
        "travel_monitor",
        "travel_kg_query",
        "travel_midway_stays",
        "travel_answer_query",
    }
    LOW_RISK_ACTIONS = {
        "travel_create_goal",
        "travel_generate_plans",
        "travel_simulate",
        "travel_recommend",
        "travel_kg_seed",
    }
    HIGH_RISK_ACTIONS = {"travel_book"}

    def evaluate(
        self, action: str, arguments: dict[str, Any], *, confirmed: bool = False
    ) -> ActionDecision:
        action_name = str(action or "").strip()
        if action_name in self.HIGH_RISK_ACTIONS:
            checks = self._basic_booking_checks(arguments)
            if any(item.startswith("missing:") for item in checks):
                return ActionDecision(
                    action=action_name,
                    tier="high_risk_mutation",
                    decision="deny",
                    requires_confirmation=True,
                    reason="Required booking fields are missing.",
                    checks=checks,
                )
            if not confirmed:
                return ActionDecision(
                    action=action_name,
                    tier="high_risk_mutation",
                    decision="confirm_required",
                    requires_confirmation=True,
                    reason="High-risk mutation requires explicit confirmation.",
                    checks=checks,
                )
            return ActionDecision(
                action=action_name,
                tier="high_risk_mutation",
                decision="allow",
                requires_confirmation=True,
                reason="Confirmed high-risk mutation.",
                checks=checks,
            )

        if action_name in self.LOW_RISK_ACTIONS:
            return ActionDecision(
                action=action_name,
                tier="low_risk_mutation",
                decision="allow",
                reason="Low-risk mutation allowed.",
                checks=["schema:ok"],
            )

        if action_name in self.READ_ONLY_ACTIONS:
            return ActionDecision(
                action=action_name,
                tier="read_only",
                decision="allow",
                reason="Read-only action allowed.",
                checks=["schema:ok"],
            )

        return ActionDecision(
            action=action_name,
            tier="unknown",
            decision="deny",
            reason="Action is not in the allowlist.",
            checks=["allowlist:missing"],
        )

    @staticmethod
    def _basic_booking_checks(arguments: dict[str, Any]) -> list[str]:
        checks = ["schema:ok", "policy:ok", "idempotency:advisory"]
        goal_id = str(arguments.get("goal_id", "")).strip()
        plan_id = str(arguments.get("plan_id", "")).strip()
        if not goal_id:
            checks.append("missing:goal_id")
        if not plan_id:
            checks.append("missing:plan_id")
        return checks
