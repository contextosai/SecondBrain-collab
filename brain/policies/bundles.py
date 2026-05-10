"""Policy bundle models and evaluator for governed runtime controls."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


Condition = dict[str, Any]


@dataclass(frozen=True)
class InvariantEnforcement:
    mode: Literal["HARD_BLOCK", "SOFT_WARN"] = "HARD_BLOCK"
    error_code: str = "POLICY_INVARIANT"


@dataclass(frozen=True)
class PolicyInvariant:
    inv_id: str
    statement: str
    scope: str = "runtime"
    when: Condition | None = None
    enforcement: InvariantEnforcement = field(default_factory=InvariantEnforcement)


@dataclass(frozen=True)
class ProofObligation:
    po_id: str
    when: Condition | None = None
    must_attach: tuple[str, ...] = ()
    fail_action: Literal["BLOCK", "WARN"] = "BLOCK"


@dataclass(frozen=True)
class BundleThen:
    allow: bool = True
    requires: tuple[str, ...] = ()
    prohibits: tuple[str, ...] = ()
    requires_approval_gate: str | None = None


@dataclass(frozen=True)
class BundleRule:
    rule_id: str
    applies_to: dict[str, str] = field(default_factory=dict)
    when: Condition | None = None
    then: BundleThen = field(default_factory=BundleThen)
    rationale: str = ""


@dataclass(frozen=True)
class PolicyBundle:
    bundle_id: str
    priority: int = 0
    rules: tuple[BundleRule, ...] = ()
    invariants: tuple[PolicyInvariant, ...] = ()
    proof_obligations: tuple[ProofObligation, ...] = ()
    prohibited_claims: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "PolicyBundle":
        source = payload.get("policy_dsl_v2") or payload

        rules_src = source.get("rules") or payload.get("policy_dsl", {}).get("rules", [])
        rules: list[BundleRule] = []
        for item in rules_src:
            then_data = item.get("then", {})
            rules.append(
                BundleRule(
                    rule_id=str(item.get("rule_id", "")),
                    applies_to={str(k): str(v) for k, v in (item.get("applies_to") or {}).items()},
                    when=(item.get("when") or item.get("if") or {}),
                    then=BundleThen(
                        allow=bool(then_data.get("allow", True)),
                        requires=tuple(str(v) for v in then_data.get("requires") or ()),
                        prohibits=tuple(str(v) for v in then_data.get("prohibits") or ()),
                        requires_approval_gate=(
                            str(then_data.get("requires_approval_gate"))
                            if then_data.get("requires_approval_gate") is not None
                            else None
                        ),
                    ),
                    rationale=str(item.get("rationale", "")),
                )
            )

        invariants: list[PolicyInvariant] = []
        for item in source.get("invariants", []):
            enforce = item.get("enforcement", {})
            invariants.append(
                PolicyInvariant(
                    inv_id=str(item.get("inv_id", "")),
                    statement=str(item.get("statement", "")),
                    scope=str(item.get("scope", "runtime")),
                    when=item.get("when") or {},
                    enforcement=InvariantEnforcement(
                        mode=str(enforce.get("mode", "HARD_BLOCK"))
                        if str(enforce.get("mode", "HARD_BLOCK")) in ("HARD_BLOCK", "SOFT_WARN")
                        else "HARD_BLOCK",
                        error_code=str(enforce.get("error_code", "POLICY_INVARIANT")),
                    ),
                )
            )

        obligations: list[ProofObligation] = []
        for item in source.get("proof_obligations", []):
            obligations.append(
                ProofObligation(
                    po_id=str(item.get("po_id", "")),
                    when=item.get("when") or {},
                    must_attach=tuple(str(v) for v in item.get("must_attach") or ()),
                    fail_action=str(item.get("fail_action", "BLOCK")),
                )
            )

        return cls(
            bundle_id=str(payload.get("bundle_id", "")),
            priority=int(payload.get("priority", 0)),
            rules=tuple(rules),
            invariants=tuple(invariants),
            proof_obligations=tuple(obligations),
            prohibited_claims=tuple(str(v) for v in source.get("prohibited_claims") or ()),
        )


@dataclass(frozen=True)
class BundleEvaluation:
    allowed: bool
    reason: str = "allowed"
    error_code: str | None = None
    active_rule_ids: tuple[str, ...] = ()
    prohibitions: tuple[str, ...] = ()
    proof_obligations: tuple[str, ...] = ()
    approval_gates: tuple[str, ...] = ()
    prohibited_claims: tuple[str, ...] = ()


class PolicyBundleEvaluator:
    """Evaluate policy bundles against runtime context."""

    def __init__(self, bundles: list[PolicyBundle] | None = None):
        self.bundles: list[PolicyBundle] = sorted(
            bundles or [], key=lambda b: b.priority, reverse=True
        )

    def add_bundle(self, bundle: PolicyBundle) -> None:
        self.bundles.append(bundle)
        self.bundles.sort(key=lambda b: b.priority, reverse=True)

    def evaluate(
        self,
        *,
        intent: str | None,
        task: str | None,
        context: dict[str, Any] | None = None,
    ) -> BundleEvaluation:
        ctx = context or {}

        # 1) Invariants are hard checks that run before rule selection.
        for bundle in self.bundles:
            for inv in bundle.invariants:
                if not match_policy_condition(inv.when, ctx):
                    continue
                if inv.enforcement.mode == "HARD_BLOCK":
                    return BundleEvaluation(
                        allowed=False,
                        reason=f"Invariant violated: {inv.inv_id}",
                        error_code=inv.enforcement.error_code,
                        prohibited_claims=bundle.prohibited_claims,
                    )

        active_rules: list[str] = []
        prohibitions: set[str] = set()
        approval_gates: set[str] = set()
        obligation_ids: set[str] = set()
        prohibited_claims: set[str] = set()

        for bundle in self.bundles:
            prohibited_claims.update(bundle.prohibited_claims)
            for po in bundle.proof_obligations:
                if match_policy_condition(po.when, ctx):
                    obligation_ids.add(po.po_id)

        denied_by: str | None = None
        for bundle in self.bundles:
            for rule in bundle.rules:
                if not self._rule_applies(rule, intent=intent, task=task):
                    continue
                if not match_policy_condition(rule.when, ctx):
                    continue
                active_rules.append(rule.rule_id)
                prohibitions.update(rule.then.prohibits)
                if rule.then.requires_approval_gate:
                    approval_gates.add(rule.then.requires_approval_gate)
                if not rule.then.allow and denied_by is None:
                    denied_by = rule.rule_id

        if denied_by is not None:
            return BundleEvaluation(
                allowed=False,
                reason=f"Blocked by policy rule: {denied_by}",
                error_code="POLICY_DENIED",
                active_rule_ids=tuple(active_rules),
                prohibitions=tuple(sorted(prohibitions)),
                proof_obligations=tuple(sorted(obligation_ids)),
                approval_gates=tuple(sorted(approval_gates)),
                prohibited_claims=tuple(sorted(prohibited_claims)),
            )

        return BundleEvaluation(
            allowed=True,
            reason="allowed",
            active_rule_ids=tuple(active_rules),
            prohibitions=tuple(sorted(prohibitions)),
            proof_obligations=tuple(sorted(obligation_ids)),
            approval_gates=tuple(sorted(approval_gates)),
            prohibited_claims=tuple(sorted(prohibited_claims)),
        )

    @staticmethod
    def _rule_applies(rule: BundleRule, *, intent: str | None, task: str | None) -> bool:
        applies_intent = rule.applies_to.get("intent")
        applies_task = rule.applies_to.get("task")
        if applies_intent and applies_intent != (intent or ""):
            return False
        if applies_task and applies_task != (task or ""):
            return False
        return True


def _nested_get(data: dict[str, Any], path: str) -> Any:
    current: Any = data
    for key in path.split("."):
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return current


def match_policy_condition(condition: Condition | None, context: dict[str, Any]) -> bool:
    """Evaluate lightweight policy conditions against runtime context."""
    if not condition:
        return True

    if "all" in condition:
        return all(match_policy_condition(c, context) for c in condition.get("all", []))
    if "any" in condition:
        return any(match_policy_condition(c, context) for c in condition.get("any", []))
    if "not" in condition:
        return not match_policy_condition(condition.get("not"), context)

    if "path" in condition:
        left = _nested_get(context, str(condition.get("path")))
        op = str(condition.get("op", "eq"))
        right = condition.get("value")
        if op == "eq":
            return left == right
        if op == "neq":
            return left != right
        if op == "gt":
            return left is not None and right is not None and left > right
        if op == "gte":
            return left is not None and right is not None and left >= right
        if op == "lt":
            return left is not None and right is not None and left < right
        if op == "lte":
            return left is not None and right is not None and left <= right
        if op == "in":
            return left in (right or [])
        if op == "contains":
            if isinstance(left, str):
                return str(right) in left
            if isinstance(left, (list, tuple, set)):
                return right in left
            return False
        return False

    # Convenience keys used by policy examples.
    if "action" in condition:
        return _nested_get(context, "action") == condition.get("action")
    if "output_contains" in condition:
        output = _nested_get(context, "output")
        return str(condition.get("output_contains")) in str(output or "")

    # Fallback: treat dict as exact-match constraints by dotted path.
    for key, value in condition.items():
        if _nested_get(context, key) != value:
            return False
    return True
