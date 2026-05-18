"""Policy engine for governed capability authorization."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from fnmatch import fnmatch
from typing import Any, Literal
from uuid import uuid4

from .bundles import PolicyBundleEvaluator


@dataclass
class PolicyDecision:
    allowed: bool
    reason: str = ""
    require_confirmation: bool = False
    prohibitions: tuple[str, ...] = field(default_factory=tuple)
    proof_obligations: tuple[str, ...] = field(default_factory=tuple)
    approval_gates: tuple[str, ...] = field(default_factory=tuple)
    active_policy_rules: tuple[str, ...] = field(default_factory=tuple)
    policy_error_code: str | None = None
    decision_id: str = field(default_factory=lambda: f"pol_{uuid4().hex}")


class PermissionMode(str, Enum):
    """Execution mode controlling write behavior."""

    ASK = "ask"
    PLAN = "plan"
    AUTO_EDIT = "auto_edit"
    BYPASS = "bypass"
    AUTO = "auto"  # Auto-classify by SafetyClass: READ_ONLY/LOCAL_WRITE auto-allow, NETWORK/DESTRUCTIVE prompt  # noqa: E501


RuleEffect = Literal["deny", "ask", "allow"]


@dataclass(frozen=True)
class PolicyRule:
    """Pattern rule for a capability + serialized args combination."""

    effect: RuleEffect
    capability_pattern: str = "*"
    args_pattern: str = "*"

    def matches(self, capability: str, serialized_args: str) -> bool:
        return fnmatch(capability, self.capability_pattern) and fnmatch(
            serialized_args, self.args_pattern
        )


@dataclass
class PolicyEngine:
    allowlist: set[str]
    deny_terms: tuple[str, ...] = field(default_factory=tuple)
    mode: PermissionMode = PermissionMode.ASK
    rules: tuple[PolicyRule, ...] = field(default_factory=tuple)
    read_only_default: bool = True
    bundle_evaluator: PolicyBundleEvaluator | None = None

    def evaluate(
        self,
        capability: str,
        serialized_args: str,
        *,
        is_read_only: bool = False,
        confirm_write: bool = False,
        intent: str | None = None,
        task: str | None = None,
        runtime_context: dict[str, Any] | None = None,
    ) -> PolicyDecision:
        bundle_prohibitions: tuple[str, ...] = ()
        bundle_obligations: tuple[str, ...] = ()
        bundle_gates: tuple[str, ...] = ()
        bundle_rules: tuple[str, ...] = ()
        bundle_error: str | None = None

        if self.bundle_evaluator is not None:
            bundle_eval = self.bundle_evaluator.evaluate(
                intent=intent,
                task=task or capability,
                context=runtime_context or {},
            )
            bundle_prohibitions = bundle_eval.prohibitions
            bundle_obligations = bundle_eval.proof_obligations
            bundle_gates = bundle_eval.approval_gates
            bundle_rules = bundle_eval.active_rule_ids
            bundle_error = bundle_eval.error_code
            if not bundle_eval.allowed:
                return PolicyDecision(
                    False,
                    bundle_eval.reason,
                    require_confirmation=False,
                    prohibitions=bundle_prohibitions,
                    proof_obligations=bundle_obligations,
                    approval_gates=bundle_gates,
                    active_policy_rules=bundle_rules,
                    policy_error_code=bundle_error,
                )

        # ── Shell command safety check (runs before bypass — always enforced) ──
        if capability in ("shell_exec", "terminal", "command_exec"):
            from brain.policies.command_safety import classify_command

            risk = classify_command(serialized_args)
            if risk.level == "blocked":
                return PolicyDecision(
                    False,
                    f"Command blocked (dangerous): {risk.reason}",
                    prohibitions=bundle_prohibitions,
                    proof_obligations=bundle_obligations,
                    approval_gates=bundle_gates,
                    active_policy_rules=bundle_rules,
                    policy_error_code="dangerous_command",
                )
            if risk.should_block:
                return PolicyDecision(
                    False,
                    f"Command blocked (dangerous): {risk.reason}",
                    require_confirmation=True,
                    prohibitions=bundle_prohibitions,
                    proof_obligations=bundle_obligations,
                    approval_gates=bundle_gates,
                    active_policy_rules=bundle_rules,
                    policy_error_code="dangerous_command",
                )
            if risk.needs_confirmation and not confirm_write:
                return PolicyDecision(
                    False,
                    f"Command requires confirmation (caution): {risk.reason}",
                    require_confirmation=True,
                    prohibitions=bundle_prohibitions,
                    proof_obligations=bundle_obligations,
                    approval_gates=bundle_gates,
                    active_policy_rules=bundle_rules,
                    policy_error_code="caution_command",
                )

        if self.mode == PermissionMode.BYPASS:
            return PolicyDecision(
                True,
                "allowed (bypass mode)",
                prohibitions=bundle_prohibitions,
                proof_obligations=bundle_obligations,
                approval_gates=bundle_gates,
                active_policy_rules=bundle_rules,
                policy_error_code=bundle_error,
            )

        matched_rules = tuple(
            rule for rule in self.rules if rule.matches(capability, serialized_args)
        )
        deny_rule = next((r for r in matched_rules if r.effect == "deny"), None)
        ask_rule = next((r for r in matched_rules if r.effect == "ask"), None)
        allow_rule = next((r for r in matched_rules if r.effect == "allow"), None)

        if deny_rule is not None:
            return PolicyDecision(
                False,
                f"Capability denied by policy rule: {capability}",
                prohibitions=bundle_prohibitions,
                proof_obligations=bundle_obligations,
                approval_gates=bundle_gates,
                active_policy_rules=bundle_rules,
                policy_error_code=bundle_error,
            )

        if capability not in self.allowlist:
            return PolicyDecision(
                False,
                f"Capability not allowlisted: {capability}",
                prohibitions=bundle_prohibitions,
                proof_obligations=bundle_obligations,
                approval_gates=bundle_gates,
                active_policy_rules=bundle_rules,
                policy_error_code=bundle_error,
            )

        lower_args = serialized_args.lower()
        for term in self.deny_terms:
            if term in lower_args:
                return PolicyDecision(
                    False,
                    f"Blocked term in arguments: {term}",
                    prohibitions=bundle_prohibitions,
                    proof_obligations=bundle_obligations,
                    approval_gates=bundle_gates,
                    active_policy_rules=bundle_rules,
                    policy_error_code=bundle_error,
                )

        if self.mode == PermissionMode.PLAN and not is_read_only:
            return PolicyDecision(
                False,
                f"Plan mode blocks write capability: {capability}",
                prohibitions=bundle_prohibitions,
                proof_obligations=bundle_obligations,
                approval_gates=bundle_gates,
                active_policy_rules=bundle_rules,
                policy_error_code=bundle_error,
            )

        if ask_rule is not None and not confirm_write:
            return PolicyDecision(
                False,
                f"Capability requires explicit confirmation (ask rule): {capability}",
                require_confirmation=True,
                prohibitions=bundle_prohibitions,
                proof_obligations=bundle_obligations,
                approval_gates=bundle_gates,
                active_policy_rules=bundle_rules,
                policy_error_code=bundle_error,
            )

        write_requires_confirmation = (
            self.read_only_default
            and not is_read_only
            and not confirm_write
            and self.mode == PermissionMode.ASK
            and allow_rule is None
        )
        if write_requires_confirmation:
            return PolicyDecision(
                False,
                f"Capability requires explicit confirmation: {capability}",
                require_confirmation=True,
                prohibitions=bundle_prohibitions,
                proof_obligations=bundle_obligations,
                approval_gates=bundle_gates,
                active_policy_rules=bundle_rules,
                policy_error_code=bundle_error,
            )

        return PolicyDecision(
            True,
            "allowed",
            prohibitions=bundle_prohibitions,
            proof_obligations=bundle_obligations,
            approval_gates=bundle_gates,
            active_policy_rules=bundle_rules,
            policy_error_code=bundle_error,
        )
