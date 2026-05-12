"""IntentContract — Phase 0 of the ContextOS harness.

A typed declaration that pins down *what* an intent is allowed to do
*before* a planner runs against it.  Reviewers diff intent contracts the
same way they diff API schemas.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator

from brain.decisions.namespace import validate_decision_key


class SideEffectLevel(str, Enum):
    """Blast radius classification for an intent's overall side effects.

    Mirrors :class:`brain.kernel.SafetyClass` but at the intent (plan)
    level rather than per-tool.
    """

    NONE = "none"  # read-only summary or research
    LOCAL = "local"  # writes only to the local workspace / vault
    NETWORK = "network"  # external reads (web fetch, third-party APIs)
    EXTERNAL = "external"  # external writes (email, calendar, posts)


class IntentContract(BaseModel):
    """Versioned contract for an intent.

    The intent key must be valid against
    :func:`brain.decisions.namespace.validate_decision_key` (``a.b.c``).
    """

    intent: str = Field(min_length=3, description="Canonical dotted key, e.g. support.refund")
    version: str = Field(default="1.0.0")
    title: str = Field(min_length=1)
    description: str = ""

    inputs: dict[str, str] = Field(default_factory=dict)
    outputs: dict[str, str] = Field(default_factory=dict)

    evidence_required: list[str] = Field(
        default_factory=list,
        description="Refs to artefacts that must be present in the run's evidence_refs.",
    )
    side_effect_level: SideEffectLevel = SideEffectLevel.NONE
    approval_tier: str = Field(default="auto", description="auto | gate | human")

    safety_modes: list[str] = Field(
        default_factory=lambda: ["normal"],
        description="Safety modes this intent may run under.",
    )
    tool_allowlist: list[str] = Field(default_factory=list)
    required_packs: list[str] = Field(default_factory=list)

    owner: str = Field(default="", description="Human owner of this contract.")
    sla: dict[str, Any] = Field(default_factory=dict)
    notes: str = ""

    @field_validator("intent")
    @classmethod
    def _validate_intent(cls, value: str) -> str:
        if not validate_decision_key(value):
            raise ValueError(f"intent {value!r} is not a valid dotted decision key")
        return value

    @field_validator("approval_tier")
    @classmethod
    def _validate_approval(cls, value: str) -> str:
        if value not in {"auto", "gate", "human"}:
            raise ValueError("approval_tier must be one of: auto, gate, human")
        return value

    def requires_human_approval(self) -> bool:
        return self.approval_tier == "human"

    def requires_gate(self) -> bool:
        return self.approval_tier in {"gate", "human"}

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


__all__ = ["IntentContract", "SideEffectLevel"]
