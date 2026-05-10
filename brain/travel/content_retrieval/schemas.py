"""Schemas for travel content retrieval evidence bundles."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ContentEntity:
    entity_id: str
    entity_type: str
    name: str
    attrs: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "entity_type": self.entity_type,
            "name": self.name,
            "attrs": dict(self.attrs),
        }


@dataclass(frozen=True)
class ContentFact:
    fact_id: str
    subject_id: str
    predicate: str
    value: str
    confidence: float = 0.7
    citation: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "fact_id": self.fact_id,
            "subject_id": self.subject_id,
            "predicate": self.predicate,
            "value": self.value,
            "confidence": round(float(self.confidence), 4),
            "citation": self.citation,
        }


@dataclass(frozen=True)
class PolicySnippet:
    policy_id: str
    text: str
    source: str = "policy_engine"
    confidence: float = 0.8

    def to_dict(self) -> dict[str, Any]:
        return {
            "policy_id": self.policy_id,
            "text": self.text,
            "source": self.source,
            "confidence": round(float(self.confidence), 4),
        }


@dataclass(frozen=True)
class ContentBundle:
    entities: list[ContentEntity] = field(default_factory=list)
    facts: list[ContentFact] = field(default_factory=list)
    policy_snippets: list[PolicySnippet] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)
    freshness: str = ""
    confidence: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "entities": [item.to_dict() for item in self.entities],
            "facts": [item.to_dict() for item in self.facts],
            "policy_snippets": [item.to_dict() for item in self.policy_snippets],
            "citations": list(self.citations),
            "freshness": self.freshness,
            "confidence": round(float(self.confidence), 4),
        }
