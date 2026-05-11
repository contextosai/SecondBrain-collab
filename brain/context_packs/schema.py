"""Context Pack schema definition."""

import json
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class RelevantFact:
    """A fact extracted from the vault with source anchor."""

    content: str
    source_anchor: str  # file:heading or file path
    relevance_score: float = 0.0

    def to_dict(self) -> dict:
        return {
            "content": self.content,
            "source_anchor": self.source_anchor,
            "relevance_score": self.relevance_score,
        }


@dataclass
class ContextPack:
    """
    A context pack containing all relevant information for answering a query.

    This is the main data structure passed to LLMs for grounded responses.
    """

    intent: str  # The user's intent or question
    schema_version: str = "context_pack.v1_compat"
    constraints: list[str] = field(default_factory=list)  # Any constraints on the answer
    preferences: list[str] = field(default_factory=list)  # User preferences to consider
    relevant_facts: list[RelevantFact] = field(default_factory=list)  # Facts with file anchors
    prior_decisions: list[str] = field(
        default_factory=list
    )  # Previous decisions that may be relevant
    open_loops: list[str] = field(default_factory=list)  # Unresolved items
    allowed_actions: list[str] = field(default_factory=list)  # Actions the response may suggest
    success_criteria: list[str] = field(default_factory=list)  # How to measure a good response
    ontology_context: str = ""  # Schema prompt context injected from OntologyService

    def to_dict(self) -> dict:
        """Convert to dictionary for JSON serialization."""
        return {
            "schema_version": self.schema_version,
            "intent": self.intent,
            "constraints": self.constraints,
            "preferences": self.preferences,
            "relevant_facts": [f.to_dict() for f in self.relevant_facts],
            "prior_decisions": self.prior_decisions,
            "open_loops": self.open_loops,
            "allowed_actions": self.allowed_actions,
            "success_criteria": self.success_criteria,
            "ontology_context": self.ontology_context,
        }

    def to_json(self, indent: Optional[int] = 2) -> str:
        """Convert to JSON string."""
        return json.dumps(self.to_dict(), indent=indent)

    @classmethod
    def from_dict(cls, data: dict) -> "ContextPack":
        """Create from dictionary."""
        relevant_facts = [
            RelevantFact(
                content=f["content"],
                source_anchor=f["source_anchor"],
                relevance_score=f.get("relevance_score", 0.0),
            )
            for f in data.get("relevant_facts", [])
        ]

        return cls(
            schema_version=data.get("schema_version", "context_pack.v1_compat"),
            intent=data.get("intent", ""),
            constraints=data.get("constraints", []),
            preferences=data.get("preferences", []),
            relevant_facts=relevant_facts,
            prior_decisions=data.get("prior_decisions", []),
            open_loops=data.get("open_loops", []),
            allowed_actions=data.get("allowed_actions", []),
            success_criteria=data.get("success_criteria", []),
            ontology_context=data.get("ontology_context", ""),
        )
