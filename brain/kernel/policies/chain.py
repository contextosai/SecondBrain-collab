"""PolicyChain — apply a fixed sequence of policies left-to-right."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .base import ChatMessage, MessagePolicy, PolicyContext


@dataclass(slots=True)
class ChainResult:
    """Outcome of a full :class:`PolicyChain` run."""

    messages: list[ChatMessage]
    context: PolicyContext = field(default_factory=PolicyContext)
    applied: list[str] = field(default_factory=list)
    changed_count: int = 0

    @property
    def changed(self) -> bool:
        return self.changed_count > 0


class PolicyChain:
    """Composes a fixed sequence of policies into a single transform.

    Policies run in order. Each receives the output of the previous step and
    a shared :class:`PolicyContext` for cross-policy notes / metadata.
    """

    def __init__(self, policies: Iterable[MessagePolicy] | None = None) -> None:
        self._policies: list[MessagePolicy] = list(policies or [])

    def add(self, policy: MessagePolicy) -> "PolicyChain":
        """Append a policy to the chain (fluent)."""
        self._policies.append(policy)
        return self

    @property
    def policies(self) -> tuple[MessagePolicy, ...]:
        return tuple(self._policies)

    def apply(
        self,
        messages: list[ChatMessage],
        context: PolicyContext | None = None,
    ) -> ChainResult:
        ctx = context or PolicyContext()
        current = list(messages)
        applied: list[str] = []
        changed_count = 0
        for policy in self._policies:
            decision = policy.apply(current, ctx)
            applied.append(str(getattr(policy, "name", policy.__class__.__name__)))
            if decision.changed:
                changed_count += 1
            current = decision.messages
        return ChainResult(
            messages=current,
            context=ctx,
            applied=applied,
            changed_count=changed_count,
        )
