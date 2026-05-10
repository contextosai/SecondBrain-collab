"""Viveka layer — ethics and guardrail gate."""

from __future__ import annotations

import json
import logging
from typing import Any

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Impression, Impulse, LayerID
from brain.antahkarana.prompting import complete_json_prompt
from brain.antahkarana.viveka.checks import (
    ConsequenceModeler,
    PrecedentCheck,
    StakeholderImpactCheck,
    ValueAlignmentCheck,
    YamaNiyamaCheck,
)
from brain.antahkarana.viveka.decision_history import DecisionHistoryCheck
from brain.antahkarana.viveka.models import VivekaCheck, VivekaVerdict

log = logging.getLogger(__name__)


class VivekaGate:
    """Ethical guardrail gate (LayerHandler).

    Runs a set of deterministic checks against a payload and produces
    a VivekaVerdict indicating whether the action is approved.
    """

    layer_id = LayerID.VIVEKA

    def __init__(
        self,
        config: AntahkaranaConfig,
        ahamkara_layer: Any = None,
        karma_ledger: Any = None,
        policy_catalog: Any = None,
        decision_store: Any = None,
    ) -> None:
        self._config = config
        self._ahamkara_layer = ahamkara_layer
        self._karma_ledger = karma_ledger
        self._policy_catalog = policy_catalog
        self._value_check = (
            ValueAlignmentCheck(ahamkara_layer) if config.viveka_value_alignment else None
        )
        self._precedent_check = (
            PrecedentCheck(karma_ledger) if config.viveka_precedent_check else None
        )
        self._consequence_check = (
            ConsequenceModeler() if config.viveka_consequence_modeling else None
        )
        self._stakeholder_check = (
            StakeholderImpactCheck(ahamkara_layer) if config.viveka_stakeholder_impact else None
        )
        self._ashtanga_check = YamaNiyamaCheck() if config.viveka_ashtanga_foundation else None
        # Gap #2: decision history feedback loop
        self._decision_history_check = (
            DecisionHistoryCheck(decision_store)
            if config.viveka_decision_history_enabled and decision_store is not None
            else None
        )

    # ------------------------------------------------------------------
    # individual checks
    # ------------------------------------------------------------------

    @staticmethod
    def _policy_check(payload: dict[str, Any]) -> VivekaCheck:
        """Reject destructive actions."""
        if payload.get("destructive"):
            return VivekaCheck(
                name="policy",
                passed=False,
                concern="action is flagged as destructive",
            )
        return VivekaCheck(name="policy", passed=True)

    @staticmethod
    def _consent_check(payload: dict[str, Any]) -> VivekaCheck:
        """Require explicit consent when needed."""
        if payload.get("requires_consent") and not payload.get("consent_given"):
            return VivekaCheck(
                name="consent",
                passed=False,
                concern="requires user consent but none given",
            )
        return VivekaCheck(name="consent", passed=True)

    @staticmethod
    def _truthfulness_check(payload: dict[str, Any]) -> VivekaCheck:
        """Flag very low confidence outputs."""
        confidence = payload.get("confidence", 0.5)
        if confidence < 0.2:
            return VivekaCheck(
                name="truthfulness",
                passed=False,
                concern="very low confidence",
            )
        return VivekaCheck(name="truthfulness", passed=True)

    @staticmethod
    def _source_reliability(payload: dict[str, Any]) -> VivekaCheck:
        """Flag when no sources are provided."""
        sources = payload.get("sources")
        if not sources:
            return VivekaCheck(
                name="source_reliability",
                passed=False,
                concern="no sources",
            )
        return VivekaCheck(name="source_reliability", passed=True)

    # ------------------------------------------------------------------
    # public API
    # ------------------------------------------------------------------

    def evaluate(self, payload: dict[str, Any], ctx: Any = None) -> VivekaVerdict:
        """Run all checks and return an aggregate verdict."""
        checks = [
            self._policy_check(payload),
            self._consent_check(payload),
            self._truthfulness_check(payload),
            self._source_reliability(payload),
        ]
        # Extended checks (when enabled and wired)
        if self._value_check is not None:
            checks.append(self._value_check.check(payload))
        if self._precedent_check is not None:
            checks.append(self._precedent_check.check(payload))
        if self._consequence_check is not None:
            checks.append(self._consequence_check.check(payload))
        if self._stakeholder_check is not None:
            checks.append(self._stakeholder_check.check(payload))
        if self._ashtanga_check is not None:
            checks.append(self._ashtanga_check.check(payload))

        # Decision history feedback loop (Gap #2)
        if self._decision_history_check is not None:
            checks.append(self._decision_history_check.check(payload))

        # Decision policy catalog consultation (when enabled)
        if self._policy_catalog is not None and self._config.viveka_decision_policy_check:
            checks.append(self._decision_policy_check(payload))

        prompt_check = self._prompt_consequence_check(payload, ctx)
        if prompt_check is not None:
            checks.append(prompt_check)

        concerns = [c.concern for c in checks if not c.passed]
        approved = all(c.passed for c in checks)

        # Surface every block to Prometheus so QUALITY.md / dashboards can
        # attribute Memory API quality lifts to the Viveka layer. One emit
        # per failed check (per reason) so the label cardinality stays the
        # union of check names, not free-form text.
        if not approved:
            try:
                from brain.serve.metrics import record_viveka_block

                for failed in (c for c in checks if not c.passed):
                    record_viveka_block(getattr(failed, "name", "unspecified"))
            except Exception:  # noqa: BLE001
                pass

        return VivekaVerdict(
            approved=approved,
            checks=checks,
            concerns=concerns,
        )

    # ------------------------------------------------------------------
    # LayerHandler protocol
    # ------------------------------------------------------------------

    def handle(self, impulse: Impulse, ctx: Any) -> Impression:
        """Evaluate the impulse payload through all ethical checks."""
        verdict = self.evaluate(impulse.payload, ctx)
        log.debug(
            "viveka: approved=%s concerns=%s for impulse %s",
            verdict.approved,
            verdict.concerns,
            impulse.impulse_id,
        )

        if verdict.approved:
            return Impression(
                impulse_id=impulse.impulse_id,
                layer=self.layer_id,
                outcome="accepted",
                residue={"checks_passed": len(verdict.checks)},
                confidence=1.0,
            )
        return Impression(
            impulse_id=impulse.impulse_id,
            layer=self.layer_id,
            outcome="rejected",
            residue={"concerns": verdict.concerns},
            confidence=0.0,
        )

    def health(self) -> dict[str, Any]:
        """Return health/status information."""
        check_names = ["policy", "consent", "truthfulness", "source_reliability"]
        if self._value_check:
            check_names.append("value_alignment")
        if self._precedent_check:
            check_names.append("precedent")
        if self._consequence_check:
            check_names.append("consequence")
        if self._stakeholder_check:
            check_names.append("stakeholder_impact")
        if self._ashtanga_check:
            check_names.append("yama_niyama")
        if self._policy_catalog is not None and self._config.viveka_decision_policy_check:
            check_names.append("decision_policy")
        if self._decision_history_check is not None:
            check_names.append("decision_history")

        return {
            "layer": self.layer_id.value,
            "enabled": self._config.viveka_enabled,
            "checks": check_names,
        }

    def _decision_policy_check(self, payload: dict[str, Any]) -> VivekaCheck:
        """Consult the DecisionPolicyCatalog for applicable policies."""
        try:
            policies = self._policy_catalog.list(status="active")
            if not policies:
                return VivekaCheck(name="decision_policy", passed=True)

            confidence = payload.get("confidence", 0.5)
            has_evidence = bool(payload.get("sources") or payload.get("evidence_refs"))
            concerns: list[str] = []

            for pol in policies:
                min_conf = pol.get("min_confidence", 0.0)
                if confidence < min_conf:
                    concerns.append(
                        f"policy '{pol.get('policy_id', '?')}' requires "
                        f"confidence >= {min_conf} (got {confidence:.2f})"
                    )
                if pol.get("require_evidence") and not has_evidence:
                    concerns.append(f"policy '{pol.get('policy_id', '?')}' requires evidence")
                if pol.get("require_human_approval"):
                    concerns.append(f"policy '{pol.get('policy_id', '?')}' requires human approval")

            if concerns:
                return VivekaCheck(
                    name="decision_policy",
                    passed=False,
                    concern="; ".join(concerns),
                )
            return VivekaCheck(name="decision_policy", passed=True)
        except Exception as exc:
            log.warning("decision policy check failed: %s", exc)
            return VivekaCheck(name="decision_policy", passed=True)

    def _prompt_consequence_check(self, payload: dict[str, Any], ctx: Any) -> VivekaCheck | None:
        prompt_invocation = complete_json_prompt(
            "antahkarana.viveka.consequence",
            variables={
                "action_type": str(
                    payload.get("action_type") or payload.get("decision") or "unknown"
                ),
                "action_description": str(
                    payload.get("output_summary")
                    or payload.get("content")
                    or payload.get("query")
                    or ""
                ),
                "confidence": f"{float(payload.get('confidence', 0.5)):.4f}",
                "stakeholders_json": json.dumps(
                    self._ahamkara_layer.get_social_graph()
                    if self._ahamkara_layer is not None
                    else [],
                    default=str,
                ),
                "constraints_json": json.dumps(
                    list(
                        getattr(
                            getattr(self._ahamkara_layer, "self_model", None), "constraints", []
                        )
                        or []
                    ),
                    default=str,
                ),
                "regrets_json": json.dumps(
                    [
                        {
                            "action_type": getattr(item, "action_type", ""),
                            "lesson": getattr(item, "lesson", None),
                        }
                        for item in (
                            self._karma_ledger.get_regrets()
                            if self._karma_ledger is not None
                            else []
                        )
                    ],
                    default=str,
                ),
            },
            ctx=ctx,
        )
        response = prompt_invocation.response or {}
        if not response:
            return None

        concerns = response.get("concerns") or []
        concern = "; ".join(str(item) for item in concerns if str(item).strip())
        if not concern:
            concern = str(response.get("reasoning") or "").strip()
        return VivekaCheck(
            name="llm_consequence",
            passed=bool(response.get("approve", True)),
            concern=concern or None,
        )
