"""Eval task definitions for grounded reasoning."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class TaskFamily(str, Enum):
    ENTITY_SEARCH = "entity_search"
    CROSS_DOC_SYNTHESIS = "cross_doc_synthesis"
    LONG_DOC_EXTRACTION = "long_doc_extraction"
    EXHAUSTIVE_RETRIEVAL = "exhaustive_retrieval"
    PROCEDURAL_REASONING = "procedural_reasoning"


class Nugget(BaseModel):
    """An atomic fact unit for nugget-based grading."""

    nugget_id: str
    text: str
    importance: float = 1.0
    required: bool = False


class EvalTask(BaseModel):
    id: str
    corpus_id: str = "default"
    task_family: TaskFamily
    prompt: str
    reference_answer: str = ""
    nuggets: list[Nugget] = Field(default_factory=list)
    canonical_entities: list[str] = Field(default_factory=list)
    expected_evidence_ids: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
