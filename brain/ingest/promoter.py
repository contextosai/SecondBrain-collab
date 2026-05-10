"""Promotion of scored segments into typed knowledge stores."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from brain.config import PromotionSettings
from brain.decisions.catalog import DecisionCatalog
from brain.ingest.artifact_store import ArtifactStore
from brain.ingest.models import DistilledArtifact, DistilledArtifactType, OpenLoopItem
from brain.knowledge import (
    EvidenceLink,
    EvidenceRepository,
    FactRecord,
    FactRepository,
    WorkflowAsset,
    WorkflowRepository,
)
from brain.memory.store import MemoryStore
from brain.state.db import get_connection
from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, domain_migrations_dir, resolve_db_path

from .contract_validator import RefineryContractValidator
from .memory_writer import MemoryTier, MemoryWriteRequest, MemoryWriter
from .types import (
    ClassificationLabel,
    NormalizedSegment,
    PromotionRecord,
    RawArtifact,
    SegmentScore,
)


def _stable_id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha1("::".join(parts).encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}"


@dataclass
class PromotionSummary:
    promotion_records: list[PromotionRecord] = field(default_factory=list)
    facts: list[str] = field(default_factory=list)
    workflows: list[str] = field(default_factory=list)
    open_loops: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    profile_memories: list[str] = field(default_factory=list)


class SegmentPromoter:
    """Promote segments into knowledge stores behind a utility gate."""

    def __init__(
        self,
        db_path: Path,
        *,
        settings: PromotionSettings,
        validator: RefineryContractValidator | None = None,
    ) -> None:
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
        run_migrations(
            self.db_path,
            migrations_dir=domain_migrations_dir(StateDatabase.KNOWLEDGE),
        )
        self.settings = settings
        self.validator = validator or RefineryContractValidator()
        self.fact_repo = FactRepository(self.db_path)
        self.workflow_repo = WorkflowRepository(self.db_path)
        self.evidence_repo = EvidenceRepository(self.db_path)
        self.artifact_store = ArtifactStore(self.db_path)
        self.memory_store = MemoryStore(self.db_path)
        self.memory_writer = MemoryWriter(self.memory_store)
        self.decision_catalog = DecisionCatalog(self.db_path)

    def promote(
        self,
        artifact: RawArtifact,
        segments: list[NormalizedSegment],
        scores: list[SegmentScore],
        *,
        min_utility: float,
        dry_run: bool = False,
    ) -> PromotionSummary:
        by_segment = {segment.segment_id: segment for segment in segments}
        summary = PromotionSummary()
        for score in scores:
            segment = by_segment.get(score.segment_id)
            if segment is None or score.utility_score < min_utility:
                continue
            label = score.classification_label
            if (
                label == ClassificationLabel.PROMOTE_TO_FACT
                and self.settings.enable_fact_extraction
            ):
                summary.promotion_records.append(
                    self._promote_fact(artifact, segment, score, dry_run=dry_run)
                )
                summary.facts.append(segment.segment_id)
            elif (
                label == ClassificationLabel.PROMOTE_TO_WORKFLOW_ASSET
                and self.settings.enable_workflow_extraction
            ):
                summary.promotion_records.append(
                    self._promote_workflow(artifact, segment, score, dry_run=dry_run)
                )
                summary.workflows.append(segment.segment_id)
            elif (
                label == ClassificationLabel.PROMOTE_TO_OPEN_LOOP
                and self.settings.enable_open_loop_extraction
            ):
                summary.promotion_records.append(
                    self._promote_open_loop(artifact, segment, score, dry_run=dry_run)
                )
                summary.open_loops.append(segment.segment_id)
            elif (
                label == ClassificationLabel.PROMOTE_TO_DECISION
                and self.settings.enable_decision_extraction
            ):
                summary.promotion_records.append(
                    self._promote_decision(artifact, segment, score, dry_run=dry_run)
                )
                summary.decisions.append(segment.segment_id)
            elif (
                label == ClassificationLabel.PROMOTE_TO_PROFILE_MEMORY
                and self.settings.enable_profile_memory_extraction
            ):
                summary.promotion_records.append(
                    self._promote_profile_memory(artifact, segment, score, dry_run=dry_run)
                )
                summary.profile_memories.append(segment.segment_id)
        return summary

    def _promote_fact(
        self,
        artifact: RawArtifact,
        segment: NormalizedSegment,
        score: SegmentScore,
        *,
        dry_run: bool,
    ) -> PromotionRecord:
        title = self._title(segment)
        fact_id = _stable_id("fact", artifact.artifact_id, segment.segment_id, title)
        canonical = segment.normalized_text.strip()
        fact = FactRecord(
            fact_id=fact_id,
            namespace=artifact.source_namespace,
            subject=artifact.title or title,
            predicate="states",
            object_text=canonical,
            canonical_text=canonical,
            confidence=score.utility_score,
            metadata_json={
                "artifact_id": artifact.artifact_id,
                "segment_id": segment.segment_id,
                "heading_path": segment.heading_path,
            },
        )
        self.validator.validate_fact(fact)
        if not dry_run:
            self.fact_repo.upsert(fact)
            self._link_evidence("fact", fact_id, artifact, segment)
            self.artifact_store.add_artifact(
                DistilledArtifact(
                    capture_id=artifact.artifact_id,
                    artifact_type=DistilledArtifactType.FACT,
                    title=title,
                    body=canonical,
                    confidence=score.utility_score,
                    utility_score=score.utility_score,
                    trust_score=score.authority_score,
                    durability_score=score.durability_score,
                    novelty_score=max(0.0, 1.0 - score.redundancy_score),
                    evidence_refs=[segment.segment_id],
                    metadata={"source": "context_refinery"},
                )
            )
            self.memory_writer.write(
                MemoryWriteRequest(
                    content=canonical,
                    category="fact",
                    importance=score.utility_score,
                    source_type="context_refinery",
                    entities=[artifact.title] if artifact.title else [],
                    metadata={"fact_id": fact_id, "evidence_refs": [segment.segment_id]},
                    tier_override=MemoryTier.LTM_ACTIVE,
                    memory_id=fact_id,
                )
            )
        return PromotionRecord(
            segment_id=segment.segment_id,
            promotion_type="fact",
            status="promoted" if not dry_run else "dry_run",
            confidence=score.utility_score,
            metadata_json={"fact_id": fact_id},
        )

    def _promote_workflow(
        self,
        artifact: RawArtifact,
        segment: NormalizedSegment,
        score: SegmentScore,
        *,
        dry_run: bool,
    ) -> PromotionRecord:
        title = self._title(segment)
        workflow_id = _stable_id("workflow", artifact.artifact_id, segment.segment_id, title)
        step_lines = [line.strip() for line in segment.normalized_text.splitlines() if line.strip()]
        asset = WorkflowAsset(
            workflow_id=workflow_id,
            title=title,
            workflow_type="command_sequence"
            if segment.segment_type.value == "command_block"
            else "procedure",
            trigger_patterns=[artifact.title or title],
            steps_markdown=segment.normalized_text,
            steps_json=[{"step": line.lstrip("-*0123456789. ").strip()} for line in step_lines],
            prerequisites=[artifact.title] if artifact.title else [],
            expected_outputs=[],
            confidence=score.utility_score,
            metadata_json={"artifact_id": artifact.artifact_id, "segment_id": segment.segment_id},
        )
        self.validator.validate_workflow(asset)
        if not dry_run:
            self.workflow_repo.upsert(asset)
            self._link_evidence("workflow", workflow_id, artifact, segment)
            self.memory_writer.write(
                MemoryWriteRequest(
                    content=segment.normalized_text,
                    category="knowledge_asset",
                    importance=score.utility_score,
                    source_type="context_refinery",
                    metadata={"workflow_id": workflow_id, "evidence_refs": [segment.segment_id]},
                    tier_override=MemoryTier.LTM_ACTIVE,
                    memory_id=workflow_id,
                )
            )
        return PromotionRecord(
            segment_id=segment.segment_id,
            promotion_type="workflow_asset",
            status="promoted" if not dry_run else "dry_run",
            confidence=score.utility_score,
            metadata_json={"workflow_id": workflow_id},
        )

    def _promote_open_loop(
        self,
        artifact: RawArtifact,
        segment: NormalizedSegment,
        score: SegmentScore,
        *,
        dry_run: bool,
    ) -> PromotionRecord:
        title = self._title(segment)
        loop_id = _stable_id("loop", artifact.artifact_id, segment.segment_id, title)
        loop = OpenLoopItem(
            open_loop_id=loop_id,
            capture_id=artifact.artifact_id,
            title=title,
            body=segment.normalized_text,
            priority=score.utility_score,
            evidence_refs=[segment.segment_id],
            metadata={"artifact_id": artifact.artifact_id, "segment_id": segment.segment_id},
        )
        self.validator.validate_open_loop(loop)
        if not dry_run:
            self.artifact_store.add_open_loop(loop)
            self._link_evidence("open_loop", loop_id, artifact, segment)
        return PromotionRecord(
            segment_id=segment.segment_id,
            promotion_type="open_loop",
            status="promoted" if not dry_run else "dry_run",
            confidence=score.utility_score,
            metadata_json={"loop_id": loop_id},
        )

    def _promote_decision(
        self,
        artifact: RawArtifact,
        segment: NormalizedSegment,
        score: SegmentScore,
        *,
        dry_run: bool,
    ) -> PromotionRecord:
        title = self._title(segment)
        decision_id = _stable_id("dec", artifact.artifact_id, segment.segment_id, title)
        impacted = [artifact.title] if artifact.title else []
        self.validator.validate_decision(
            {
                "decision_id": decision_id,
                "title": title,
                "canonical_text": segment.normalized_text,
                "decision_type": "captured_decision",
                "status": "active",
                "rationale": segment.normalized_text,
                "impact_scope": artifact.source_namespace,
                "confidence": score.utility_score,
                "decided_at": None,
                "superseded_by": None,
                "metadata_json": {
                    "artifact_id": artifact.artifact_id,
                    "segment_id": segment.segment_id,
                    "impacted_entities": impacted,
                },
            }
        )
        if not dry_run:
            with get_connection(self.db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO decision_catalog (
                        decision_id, title, rationale, alternatives_json, impacted_entities_json,
                        source_path, line_no, project, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                    ON CONFLICT(decision_id) DO UPDATE SET
                        title=excluded.title,
                        rationale=excluded.rationale,
                        impacted_entities_json=excluded.impacted_entities_json,
                        source_path=excluded.source_path,
                        line_no=excluded.line_no,
                        project=excluded.project
                    """,
                    (
                        decision_id,
                        title,
                        segment.normalized_text,
                        "[]",
                        json.dumps(impacted, ensure_ascii=True),
                        f"artifact://{artifact.artifact_id}",
                        int(segment.segment_index),
                        artifact.source_namespace,
                    ),
                )
            self._link_evidence("decision", decision_id, artifact, segment)
        return PromotionRecord(
            segment_id=segment.segment_id,
            promotion_type="decision",
            status="promoted" if not dry_run else "dry_run",
            confidence=score.utility_score,
            metadata_json={"decision_id": decision_id},
        )

    def _promote_profile_memory(
        self,
        artifact: RawArtifact,
        segment: NormalizedSegment,
        score: SegmentScore,
        *,
        dry_run: bool,
    ) -> PromotionRecord:
        memory_id = _stable_id("pref", artifact.artifact_id, segment.segment_id)
        if not dry_run:
            self.memory_writer.write(
                MemoryWriteRequest(
                    content=segment.normalized_text,
                    category="preference",
                    importance=score.utility_score,
                    source_type="context_refinery",
                    metadata={
                        "artifact_id": artifact.artifact_id,
                        "evidence_refs": [segment.segment_id],
                    },
                    tier_override=MemoryTier.LTM_ACTIVE,
                    memory_id=memory_id,
                )
            )
            self._link_evidence("preference", memory_id, artifact, segment)
        return PromotionRecord(
            segment_id=segment.segment_id,
            promotion_type="profile_memory",
            status="promoted" if not dry_run else "dry_run",
            confidence=score.utility_score,
            metadata_json={"memory_id": memory_id},
        )

    def _link_evidence(
        self,
        target_type: str,
        target_id: str,
        artifact: RawArtifact,
        segment: NormalizedSegment,
    ) -> None:
        self.evidence_repo.add(
            EvidenceLink(
                evidence_id=_stable_id("evi", target_type, target_id, segment.segment_id),
                target_type=target_type,
                target_id=target_id,
                artifact_id=artifact.artifact_id,
                segment_id=segment.segment_id,
                evidence_rank=1,
                evidence_role="source_segment",
                quote_text=segment.normalized_text[:400],
                metadata_json={"source_uri": artifact.source_uri},
            )
        )

    @staticmethod
    def _title(segment: NormalizedSegment) -> str:
        if segment.heading_path:
            return segment.heading_path.split(" / ")[-1]
        first_line = segment.normalized_text.splitlines()[0].strip()
        title = re.sub(r"^[#*\-\d.\s]+", "", first_line).strip()
        return title[:120] or segment.segment_type.value
