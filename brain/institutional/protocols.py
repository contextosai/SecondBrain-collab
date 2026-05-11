"""Loader and evaluator for institutional role protocols."""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

import yaml

from .models import (
    AgentRole,
    DecisionRight,
    MemoryWriteItem,
    MemoryWriteProposal,
    RoleProtocol,
    RoleProtocolRule,
    RoleProtocolSet,
)


class InstitutionalProtocolRegistry:
    """Validated role-protocol registry with convenience lookups."""

    def __init__(self, registry: RoleProtocolSet) -> None:
        self._registry = registry
        self._by_id = {protocol.protocol_id: protocol for protocol in registry.protocols}

    @property
    def registry(self) -> RoleProtocolSet:
        return self._registry

    def get_protocol(self, protocol_id: str | None = None) -> RoleProtocol:
        effective_id = protocol_id or self._registry.default_protocol_id
        protocol = self._by_id.get(effective_id)
        if protocol is None:
            raise KeyError(f"Unknown institutional protocol: {effective_id}")
        return protocol

    def rule_for(
        self,
        role: AgentRole,
        *,
        protocol_id: str | None = None,
    ) -> RoleProtocolRule | None:
        protocol = self.get_protocol(protocol_id)
        for rule in protocol.rules:
            if rule.role == role:
                return rule
        return None

    def allows(
        self,
        role: AgentRole,
        right: DecisionRight,
        *,
        protocol_id: str | None = None,
    ) -> bool:
        rule = self.rule_for(role, protocol_id=protocol_id)
        if rule is None:
            return False
        return right in rule.decision_rights

    def allows_memory_type(
        self,
        role: AgentRole,
        memory_type: str,
        *,
        protocol_id: str | None = None,
    ) -> bool:
        rule = self.rule_for(role, protocol_id=protocol_id)
        if rule is None or not rule.may_persist_memory:
            return False
        if not rule.memory_types:
            return False
        return memory_type in rule.memory_types

    def sanitize_memory_write_proposal(
        self,
        proposal: MemoryWriteProposal,
        *,
        protocol_id: str | None = None,
    ) -> tuple[MemoryWriteProposal, list[str]]:
        violations: list[str] = []
        allowed_items: list[MemoryWriteItem] = []

        if not self.allows(
            proposal.owner_role,
            proposal.decision_right,
            protocol_id=protocol_id,
        ):
            violations.append(
                "memory_write_proposal owner_role="
                f"{proposal.owner_role.value} lacks decision_right={proposal.decision_right.value}"
            )

        proposal_rule = self.rule_for(proposal.owner_role, protocol_id=protocol_id)
        if proposal_rule is None or not proposal_rule.may_persist_memory:
            violations.append(
                f"memory_write_proposal owner_role={proposal.owner_role.value} may not persist memory"  # noqa: E501
            )

        for item in proposal.items:
            item_violations = list(self._memory_item_violations(item, protocol_id=protocol_id))
            if item_violations:
                violations.extend(item_violations)
                continue
            allowed_items.append(item)

        sanitized = proposal.model_copy(
            update={
                "items": allowed_items,
            }
        )
        return sanitized, violations

    def execution_violations(
        self,
        role: AgentRole,
        decision_right: DecisionRight,
        *,
        requires_side_effects: bool = False,
        protocol_id: str | None = None,
    ) -> list[str]:
        violations: list[str] = []
        rule = self.rule_for(role, protocol_id=protocol_id)
        if rule is None:
            return [f"execution owner_role={role.value} has no protocol rule"]
        if not self.allows(role, decision_right, protocol_id=protocol_id):
            violations.append(
                f"execution owner_role={role.value} lacks decision_right={decision_right.value}"
            )
        if requires_side_effects and not rule.may_execute_side_effects:
            violations.append(f"execution owner_role={role.value} may not execute side effects")
        return violations

    def _memory_item_violations(
        self,
        item: MemoryWriteItem,
        *,
        protocol_id: str | None = None,
    ) -> Iterable[str]:
        item_rule = self.rule_for(item.owner, protocol_id=protocol_id)
        if item_rule is None:
            yield f"memory_write_item owner_role={item.owner.value} has no protocol rule"
            return
        if not item_rule.may_persist_memory:
            yield f"memory_write_item owner_role={item.owner.value} may not persist memory"
        if not self.allows(item.owner, DecisionRight.PERSIST, protocol_id=protocol_id):
            yield f"memory_write_item owner_role={item.owner.value} lacks decision_right=persist"
        if not self.allows_memory_type(item.owner, item.memory_type, protocol_id=protocol_id):
            yield (
                "memory_write_item owner_role="
                f"{item.owner.value} may not persist memory_type={item.memory_type}"
            )


def load_role_protocols(path: Path) -> InstitutionalProtocolRegistry:
    registry_path = Path(path)
    if not registry_path.exists():
        raise ValueError(f"Role protocol registry not found: {registry_path}")

    try:
        raw = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid YAML in {registry_path}: {exc}") from exc
    except OSError as exc:
        raise ValueError(f"Unable to read role protocol registry {registry_path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ValueError(f"Role protocol registry root must be a mapping: {registry_path}")

    try:
        model = RoleProtocolSet.model_validate(raw)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"Invalid role protocol registry {registry_path}: {exc}") from exc

    model.protocols = sorted(model.protocols, key=lambda item: item.protocol_id)
    return InstitutionalProtocolRegistry(model)
