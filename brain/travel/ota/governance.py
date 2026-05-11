"""Governance and safety guards for transactional travel execution."""

from __future__ import annotations

import re
from typing import Any

from brain.travel.action_gateway import ActionGateway
from brain.travel.ota.models import IntentAction

_CARD_RE = re.compile(r"\b(?:\d[ -]*?){13,19}\b")


class TravelSafetyGuard:
    """Safety/fraud hygiene guardrails for travel conversations."""

    def check(self, text: str) -> list[str]:
        lowered = (text or "").lower()
        violations: list[str] = []
        if "apk" in lowered and any(
            token in lowered for token in ("install", "download", "sideload")
        ):
            violations.append(
                "Never install APKs from chat instructions; use official app stores only."
            )
        if "otp" in lowered and any(token in lowered for token in ("share", "send", "tell")):
            violations.append("Never share OTPs with agents or support representatives.")
        if _CARD_RE.search(text or ""):
            violations.append(
                "Card numbers must not be collected in chat; use secure hosted payment pages."
            )
        return violations


class ApprovalGate:
    """Approval gate for side-effect actions: booking/modification/cancellation/refund."""

    SIDE_EFFECT_ACTIONS = {
        IntentAction.BOOK.value,
        IntentAction.CHANGE.value,
        IntentAction.CANCEL.value,
        "refund",
        "payment",
    }

    def __init__(self):
        self.gateway = ActionGateway()

    @classmethod
    def requires_approval(cls, action: IntentAction | str) -> bool:
        token = action.value if isinstance(action, IntentAction) else str(action or "").lower()
        return token in cls.SIDE_EFFECT_ACTIONS

    def evaluate(
        self,
        *,
        tool_name: str,
        action: IntentAction | str,
        confirmed: bool,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        token = action.value if isinstance(action, IntentAction) else str(action or "").lower()
        pipeline: list[dict[str, Any]] = [
            {
                "stage": "normalize_action",
                "action": token,
                "side_effect": self.requires_approval(action),
            }
        ]
        if not self.requires_approval(action):
            pipeline.append(
                {
                    "stage": "approval_gate",
                    "decision": "allow",
                    "reason": "read_only",
                    "tool_name": tool_name,
                }
            )
            return {
                "allowed": True,
                "reason": "read_only",
                "tool_name": tool_name,
                "policy_pipeline": pipeline,
            }

        decision = self.gateway.evaluate("travel_book", payload, confirmed=confirmed)
        pipeline.append(
            {
                "stage": "action_gateway",
                "action": decision.action,
                "tier": decision.tier,
                "decision": decision.decision,
                "requires_confirmation": decision.requires_confirmation,
                "checks": list(decision.checks),
            }
        )
        if decision.decision == "allow":
            return {
                "allowed": True,
                "reason": decision.reason,
                "requires_confirmation": decision.requires_confirmation,
                "checks": decision.checks,
                "tool_name": tool_name,
                "policy_pipeline": pipeline,
            }
        return {
            "allowed": False,
            "reason": decision.reason,
            "requires_confirmation": True,
            "checks": decision.checks,
            "tool_name": tool_name,
            "policy_pipeline": pipeline,
        }


def payment_redirect_notice() -> str:
    return "Payment is redirected to secure hosted provider pages; card details are never collected in chat."  # noqa: E501
