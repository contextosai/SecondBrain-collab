"""Typed models for the segment-level context refinery."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field


class SegmentType(str, Enum):
    DOCUMENT_SECTION = "document_section"
    HEADING_BLOCK = "heading_block"
    PARAGRAPH = "paragraph"
    CODE_BLOCK = "code_block"
    COMMAND_BLOCK = "command_block"
    TABLE_BLOCK = "table_block"
    TRANSCRIPT_TURN = "transcript_turn"
    ACTION_ITEM = "action_item"
    DECISION_CANDIDATE = "decision_candidate"
    QA_PAIR = "qa_pair"
    LIST_BLOCK = "list_block"
    CONFIG_BLOCK = "config_block"


class ClassificationLabel(str, Enum):
    DISCARD = "discard"
    ARCHIVE_ONLY = "archive_only"
    INDEX_FOR_SEARCH = "index_for_search"
    PROMOTE_TO_FACT = "promote_to_fact"
    PROMOTE_TO_DECISION = "promote_to_decision"
    PROMOTE_TO_OPEN_LOOP = "promote_to_open_loop"
    PROMOTE_TO_WORKFLOW_ASSET = "promote_to_workflow_asset"
    PROMOTE_TO_PROFILE_MEMORY = "promote_to_profile_memory"


def _segment_id(artifact_id: str, index: int) -> str:
    return f"seg_{artifact_id}_{index:04d}"


def _promotion_id() -> str:
    return f"prom_{uuid4().hex}"


class RawArtifact(BaseModel):
    artifact_id: str
    source_type: str
    source_uri: str | None = None
    source_namespace: str | None = None
    content_type: str | None = None
    title: str | None = None
    author: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    ingested_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    checksum: str | None = None
    session_id: str | None = None
    trace_id: str | None = None
    sensitivity: str | None = None
    language: str | None = None
    extraction_status: str = "received"
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    body_text: str | None = None
    body_bytes_path: str | None = None
    parent_artifact_id: str | None = None


class NormalizedSegment(BaseModel):
    segment_id: str
    artifact_id: str
    segment_index: int
    segment_type: SegmentType
    heading_path: str | None = None
    speaker: str | None = None
    start_offset: int = 0
    end_offset: int = 0
    normalized_text: str
    raw_text: str | None = None
    tokens_estimate: int = 0
    language: str | None = None
    quoted_fraction: float = 0.0
    boilerplate_fraction: float = 0.0
    metadata_json: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def create(
        cls,
        *,
        artifact_id: str,
        segment_index: int,
        segment_type: SegmentType,
        normalized_text: str,
        raw_text: str | None = None,
        heading_path: str | None = None,
        speaker: str | None = None,
        start_offset: int = 0,
        end_offset: int = 0,
        language: str | None = None,
        quoted_fraction: float = 0.0,
        boilerplate_fraction: float = 0.0,
        metadata_json: dict[str, Any] | None = None,
    ) -> "NormalizedSegment":
        return cls(
            segment_id=_segment_id(artifact_id, segment_index),
            artifact_id=artifact_id,
            segment_index=segment_index,
            segment_type=segment_type,
            heading_path=heading_path,
            speaker=speaker,
            start_offset=start_offset,
            end_offset=end_offset,
            normalized_text=normalized_text,
            raw_text=raw_text or normalized_text,
            tokens_estimate=max(1, int(len(normalized_text.split()) * 1.3)),
            language=language,
            quoted_fraction=quoted_fraction,
            boilerplate_fraction=boilerplate_fraction,
            metadata_json=metadata_json or {},
        )


class SegmentScore(BaseModel):
    segment_id: str
    signal_score: float
    specificity_score: float
    durability_score: float
    actionability_score: float
    authority_score: float
    freshness_score: float
    redundancy_score: float
    noise_score: float
    evidence_score: float
    utility_score: float
    classification_label: ClassificationLabel
    scoring_version: str
    reasoning_json: dict[str, Any] = Field(default_factory=dict)


class PromotionRecord(BaseModel):
    promotion_id: str = Field(default_factory=_promotion_id)
    segment_id: str
    promotion_type: str
    status: str
    confidence: float | None = None
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    metadata_json: dict[str, Any] = Field(default_factory=dict)
