"""Pydantic v2 models for the first-class SKILL.md subsystem."""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class SkillFrontmatter(BaseModel):
    """Parsed YAML frontmatter from a SKILL.md file."""

    name: str = Field(..., min_length=1, max_length=128)
    description: str = Field(..., min_length=1, max_length=1024)
    version: str = Field(default="0.1.0")
    triggers: list[str] = Field(default_factory=list)
    negative_triggers: list[str] = Field(default_factory=list)
    allowed_tools: list[str] = Field(default_factory=list)
    required_tools: list[str] = Field(default_factory=list)
    trust_level: str = Field(default="local")
    safety_class: str = Field(default="standard")
    examples: list[dict[str, Any]] = Field(default_factory=list)
    tests: list[dict[str, Any]] = Field(default_factory=list)
    performance: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


class SkillManifest(BaseModel):
    """Metadata-only representation of a discovered skill (Level 1 disclosure)."""

    frontmatter: SkillFrontmatter
    path: Path
    content_hash: str = ""
    mtime: float = 0.0

    @property
    def name(self) -> str:
        return self.frontmatter.name

    @property
    def description(self) -> str:
        return self.frontmatter.description

    @property
    def required_tools(self) -> list[str]:
        return sorted(set(self.frontmatter.required_tools) | set(self.frontmatter.allowed_tools))

    @property
    def trust_level(self) -> str:
        return self.frontmatter.trust_level

    @property
    def safety_class(self) -> str:
        return self.frontmatter.safety_class


class SkillLoadState(BaseModel):
    """Full skill content including body text (Level 2 disclosure)."""

    manifest: SkillManifest
    body: str = ""
    linked_files: dict[str, str] = Field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.manifest.name


class SkillRouteReason(str, Enum):
    """Why a skill was selected or rejected during routing."""

    TRIGGER_MATCH = "trigger_match"
    KEYWORD_OVERLAP = "keyword_overlap"
    USE_WHEN_BOOST = "use_when_boost"
    NEGATIVE_TRIGGER = "negative_trigger"
    BELOW_THRESHOLD = "below_threshold"
    CAP_EXCEEDED = "cap_exceeded"


class SkillRouteDecision(BaseModel):
    """Explainability record for a single skill's routing outcome."""

    skill_name: str
    selected: bool
    score: float = 0.0
    reasons: list[SkillRouteReason] = Field(default_factory=list)
    matched_triggers: list[str] = Field(default_factory=list)
    matched_keywords: list[str] = Field(default_factory=list)
    penalties: list[str] = Field(default_factory=list)
