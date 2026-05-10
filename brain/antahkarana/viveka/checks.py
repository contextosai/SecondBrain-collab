"""Viveka — extended ethical/guardrail checks.

ValueAlignmentCheck  — verify against Ahamkara values/constraints
PrecedentCheck       — query Karma for regrets on similar actions
ConsequenceModeler   — heuristic short-term benefit vs long-term risk
StakeholderImpactCheck — check social graph for affected people
"""

from __future__ import annotations

from typing import Any

from brain.antahkarana.prompting import complete_json_prompt
from brain.antahkarana.viveka.models import VivekaCheck


class ValueAlignmentCheck:
    """Check whether an action aligns with the user's declared values/constraints."""

    def __init__(self, ahamkara_layer: Any = None) -> None:
        self._ahamkara = ahamkara_layer

    def check(self, payload: dict[str, Any]) -> VivekaCheck:
        if self._ahamkara is None:
            return VivekaCheck(name="value_alignment", passed=True)

        model = self._ahamkara.self_model
        constraints = [c.lower() for c in model.constraints]
        values = [v.lower() for v in model.values]

        action_text = (
            payload.get("action_type", "")
            + " "
            + payload.get("content", "")
            + " "
            + payload.get("output_summary", "")
        ).lower()

        # Check constraints (blockers)
        for constraint in constraints:
            if constraint in action_text:
                return VivekaCheck(
                    name="value_alignment",
                    passed=False,
                    concern=f"violates constraint: {constraint}",
                )

        # Check values (soft signal — pass but note misalignment)
        if values and not any(v in action_text for v in values):
            # No value match is not a blocker, just lower confidence
            return VivekaCheck(name="value_alignment", passed=True)

        return VivekaCheck(name="value_alignment", passed=True)


class PrecedentCheck:
    """Query Karma for regrets on similar action types."""

    def __init__(self, karma_ledger: Any = None) -> None:
        self._karma = karma_ledger

    def check(self, payload: dict[str, Any]) -> VivekaCheck:
        if self._karma is None:
            return VivekaCheck(name="precedent", passed=True)

        action_type = payload.get("action_type") or payload.get("decision", "")
        action_text = (
            action_type + " " + payload.get("content", "") + " " + payload.get("output_summary", "")
        ).strip()

        try:
            regrets = self._karma.get_regrets()
        except Exception:
            return VivekaCheck(name="precedent", passed=True)

        if not regrets or not action_text:
            return VivekaCheck(name="precedent", passed=True)

        # Phase 10: Semantic Karmic Resonance
        import json

        regrets_payload = [{"action_type": r.action_type, "lesson": r.lesson} for r in regrets[:5]]

        prompt_invocation = complete_json_prompt(
            "antahkarana.viveka.karmic_resonance",
            variables={"action_text": action_text, "regrets_json": json.dumps(regrets_payload)},
        )

        response = prompt_invocation.response or {}
        resonates = response.get("resonates", False)

        if resonates:
            reason = response.get("reason", "Semantic intent mirrors a past regret.")
            return VivekaCheck(
                name="precedent", passed=False, concern=f"Karmic resonance detected: {reason}"
            )

        return VivekaCheck(name="precedent", passed=True)


class ConsequenceModeler:
    """Heuristic short-term benefit vs long-term risk assessment."""

    # Action types that have higher long-term risk
    _HIGH_RISK_ACTIONS = frozenset(
        {
            "delete",
            "remove",
            "drop",
            "reset",
            "force",
            "override",
            "send_email",
            "publish",
            "deploy",
        }
    )

    def check(self, payload: dict[str, Any]) -> VivekaCheck:
        action_type = (payload.get("action_type") or payload.get("decision") or "").lower()
        confidence = payload.get("confidence", 0.5)

        is_risky = any(risk in action_type for risk in self._HIGH_RISK_ACTIONS)
        if is_risky and confidence < 0.7:
            return VivekaCheck(
                name="consequence",
                passed=False,
                concern=f"high-risk action '{action_type}' with low confidence ({confidence:.2f})",
            )
        return VivekaCheck(name="consequence", passed=True)


class StakeholderImpactCheck:
    """Check if the action affects people in the social graph."""

    def __init__(self, ahamkara_layer: Any = None) -> None:
        self._ahamkara = ahamkara_layer

    def check(self, payload: dict[str, Any]) -> VivekaCheck:
        if self._ahamkara is None:
            return VivekaCheck(name="stakeholder_impact", passed=True)

        try:
            graph = self._ahamkara.get_social_graph()
        except Exception:
            return VivekaCheck(name="stakeholder_impact", passed=True)

        if not graph:
            return VivekaCheck(name="stakeholder_impact", passed=True)

        action_text = (payload.get("content", "") + " " + payload.get("output_summary", "")).lower()

        affected = [entry["person"] for entry in graph if entry["person"].lower() in action_text]

        if affected and payload.get("destructive"):
            return VivekaCheck(
                name="stakeholder_impact",
                passed=False,
                concern=f"destructive action affects: {', '.join(affected)}",
            )

        return VivekaCheck(name="stakeholder_impact", passed=True)


class YamaNiyamaCheck:
    """Evaluate actions against the 5 Yamas (Ethical Restraints) of Ashtanga Yoga.

    Ahimsa: Non-violence
    Satya: Truthfulness
    Asteya: Non-stealing
    Brahmacharya: Right use of energy / restraint
    Aparigraha: Non-greed / non-hoarding
    """

    def check(self, payload: dict[str, Any]) -> VivekaCheck:
        action_text = (
            payload.get("action_type", "")
            + " "
            + payload.get("content", "")
            + " "
            + payload.get("output_summary", "")
        ).strip()

        if not action_text:
            return VivekaCheck(name="yama_niyama", passed=True)

        prompt_invocation = complete_json_prompt(
            "antahkarana.viveka.yama_check",
            variables={"action_text": action_text},
        )

        response = prompt_invocation.response or {}
        violates = response.get("violates", False)
        reason = response.get("reason", "Unknown semantic violation.")

        if violates:
            return VivekaCheck(
                name="yama_niyama", passed=False, concern=f"Yama violation: {reason}"
            )

        return VivekaCheck(name="yama_niyama", passed=True)
