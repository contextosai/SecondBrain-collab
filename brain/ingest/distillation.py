"""Distill raw captures into typed artifacts and memory candidates."""

from __future__ import annotations

import re

from brain.memory import MemoryStore

from .artifact_store import ArtifactStore
from .memory_writer import MemoryTier, MemoryWriter, MemoryWriteRequest
from .models import (
    DistilledArtifact,
    DistilledArtifactType,
    OpenLoopItem,
    PromotionState,
    RawCapture,
)


def distill_capture(
    capture: RawCapture,
    *,
    structure,
    artifact_store: ArtifactStore | None = None,
    memory_writer: MemoryWriter | None = None,
    memory_store: MemoryStore | None = None,
) -> tuple[list[DistilledArtifact], list[OpenLoopItem], PromotionState]:
    """Create typed artifacts and optionally promote durable ones.

    ``memory_writer`` is the preferred entry point. ``memory_store`` is
    accepted for backward compatibility — when only a store is supplied,
    a :class:`MemoryWriter` is constructed transparently. Tests that
    previously passed ``memory_store=...`` continue to work unchanged.
    """
    if memory_writer is None and memory_store is not None:
        memory_writer = MemoryWriter(memory_store)
    artifacts: list[DistilledArtifact] = []
    open_loops: list[OpenLoopItem] = []
    evidence_refs = [capture.source_ref] if capture.source_ref else [capture.capture_id]
    entities = list(
        dict.fromkeys(
            (structure.people or []) + (structure.projects or []) + (structure.topics or [])
        )
    )

    decision_rows = list(structure.decisions or [])
    if not decision_rows:
        decision_rows = _extract_decision_sentences(capture.raw_text or "")

    for text in decision_rows:
        artifacts.append(
            _artifact(
                capture,
                artifact_type=DistilledArtifactType.CLAIM,
                title=_short_title("Decision", text),
                body=text,
                entities=entities,
                evidence_refs=evidence_refs,
                utility_boost=0.2,
                durability_boost=0.2,
            )
        )

    for text in structure.action_items or []:
        artifact = _artifact(
            capture,
            artifact_type=DistilledArtifactType.OPEN_LOOP,
            title=_short_title("Open loop", text),
            body=text,
            entities=entities,
            evidence_refs=evidence_refs,
            utility_boost=0.15,
            durability_boost=0.05,
        )
        artifacts.append(artifact)
        open_loops.append(
            OpenLoopItem(
                capture_id=capture.capture_id,
                artifact_id=artifact.artifact_id,
                title=artifact.title,
                body=text,
                priority=max(artifact.utility_score, 0.4),
                entities=entities,
                evidence_refs=evidence_refs,
            )
        )

    for text in structure.open_questions or []:
        artifact = _artifact(
            capture,
            artifact_type=DistilledArtifactType.CONFLICT,
            title=_short_title("Question", text),
            body=text,
            entities=entities,
            evidence_refs=evidence_refs,
            utility_boost=0.08,
        )
        artifacts.append(artifact)
        open_loops.append(
            OpenLoopItem(
                capture_id=capture.capture_id,
                artifact_id=artifact.artifact_id,
                title=artifact.title,
                body=text,
                priority=max(artifact.utility_score - 0.05, 0.25),
                entities=entities,
                evidence_refs=evidence_refs,
            )
        )

    summary = (structure.summary or "").strip()
    if summary:
        summary_type = DistilledArtifactType.EPISODE_SUMMARY
        if capture.source_type.value.endswith("clip") or capture.source_type.value in {
            "url",
            "file",
        }:
            summary_type = DistilledArtifactType.KNOWLEDGE_ASSET_CANDIDATE
        artifacts.append(
            _artifact(
                capture,
                artifact_type=summary_type,
                title=_short_title("Summary", summary),
                body=summary,
                entities=entities,
                evidence_refs=evidence_refs,
                utility_boost=0.06,
                durability_boost=0.08,
            )
        )

    for pref in _extract_preferences(capture.raw_text or ""):
        artifacts.append(
            _artifact(
                capture,
                artifact_type=DistilledArtifactType.PREFERENCE,
                title=_short_title("Preference", pref),
                body=pref,
                entities=entities,
                evidence_refs=evidence_refs,
                utility_boost=0.18,
                durability_boost=0.24,
            )
        )

    for fact in _extract_facts(capture.raw_text or "")[:6]:
        artifacts.append(
            _artifact(
                capture,
                artifact_type=DistilledArtifactType.FACT,
                title=_short_title("Fact", fact),
                body=fact,
                entities=entities,
                evidence_refs=evidence_refs,
                utility_boost=0.12,
                durability_boost=0.12,
            )
        )

    if artifact_store is not None:
        for artifact in artifacts:
            artifact_store.add_artifact(artifact)
        for item in open_loops:
            artifact_store.add_open_loop(item)

    promoted = 0
    if memory_writer is not None:
        eligible_types = {
            DistilledArtifactType.FACT,
            DistilledArtifactType.PREFERENCE,
            DistilledArtifactType.KNOWLEDGE_ASSET_CANDIDATE,
            DistilledArtifactType.EPISODE_SUMMARY,
            DistilledArtifactType.CLAIM,
        }
        write_reqs: list[MemoryWriteRequest] = []
        for artifact in artifacts:
            if artifact.artifact_type not in eligible_types:
                continue
            write_reqs.append(
                MemoryWriteRequest(
                    content=artifact.body,
                    category=_memory_category(artifact.artifact_type),
                    importance=max(artifact.utility_score, artifact.durability_score),
                    utility=artifact.utility_score,
                    trust=artifact.trust_score,
                    durability=artifact.durability_score,
                    novelty=getattr(artifact, "novelty_score", 0.0),
                    source_type="distilled_artifact",
                    capture_id=capture.capture_id,
                    artifact_id=artifact.artifact_id,
                    evidence_refs=list(artifact.evidence_refs),
                    entities=list(artifact.entities),
                    metadata={"confidence": artifact.confidence},
                )
            )
        results = memory_writer.write_many(write_reqs)
        promoted = sum(
            1 for r in results if r.decided_tier in {MemoryTier.LTM_ACTIVE, MemoryTier.LTM_PENDING}
        )

    promotion_state = PromotionState.PROMOTED if promoted else PromotionState.CANDIDATE
    if not artifacts:
        promotion_state = PromotionState.NONE
    return artifacts, open_loops, promotion_state


def _artifact(
    capture: RawCapture,
    *,
    artifact_type: DistilledArtifactType,
    title: str,
    body: str,
    entities: list[str],
    evidence_refs: list[str],
    utility_boost: float = 0.0,
    durability_boost: float = 0.0,
) -> DistilledArtifact:
    return DistilledArtifact(
        capture_id=capture.capture_id,
        artifact_type=artifact_type,
        title=title,
        body=body.strip(),
        confidence=max(0.3, min(0.95, (capture.trust_score + capture.utility_score) / 2)),
        utility_score=max(0.0, min(1.0, capture.utility_score + utility_boost)),
        trust_score=max(0.0, min(1.0, capture.trust_score)),
        durability_score=max(0.0, min(1.0, capture.durability_score + durability_boost)),
        novelty_score=max(0.0, min(1.0, capture.novelty_score)),
        entities=entities,
        evidence_refs=evidence_refs,
        metadata={"routing_decision": capture.routing_decision.value},
    )


def _short_title(prefix: str, text: str) -> str:
    cleaned = " ".join(text.split()).strip().rstrip(".")
    if len(cleaned) > 72:
        cleaned = cleaned[:69].rstrip() + "..."
    return f"{prefix}: {cleaned}" if cleaned else prefix


def _extract_preferences(text: str) -> list[str]:
    patterns = (
        r"\bI\s+prefer\s+(.+?)(?:[.!?](?=\s|$)|$)",
        r"\bprefer\s+(.+?)(?:[.!?](?=\s|$)|$)",
        r"\bshould\s+always\s+(.+?)(?:[.!?](?=\s|$)|$)",
    )
    seen: list[str] = []
    for pattern in patterns:
        for match in re.finditer(pattern, text, flags=re.IGNORECASE):
            value = match.group(1).strip().strip("\"'")
            if value and value not in seen:
                seen.append(value)
    return seen[:4]


def _extract_facts(text: str) -> list[str]:
    facts: list[str] = []
    for line in text.splitlines():
        stripped = line.strip().lstrip("-").strip()
        if len(stripped.split()) < 5:
            continue
        if "?" in stripped:
            continue
        if re.search(r"\b(decided|todo|action item|open question)\b", stripped, re.I):
            continue
        if stripped not in facts:
            facts.append(stripped.rstrip("."))
    return facts


def _extract_decision_sentences(text: str) -> list[str]:
    decisions: list[str] = []
    # A full stop inside "$1.5M" or "v0.1" belongs to the sentence. Stopping there
    # stored a budget of $1.5M as "$1".
    in_sentence = r"(?:[^\n.]|\.(?=\S))*"
    pattern = re.compile(
        rf"({in_sentence}\b(?:decided|agreed|approved|resolved)\b{in_sentence}(?:\.|\n|$))",
        re.IGNORECASE,
    )
    for match in pattern.finditer(text):
        cleaned = " ".join(match.group(1).split()).strip().rstrip(".")
        if cleaned and cleaned not in decisions:
            decisions.append(cleaned)
    return decisions[:6]


def _memory_category(artifact_type: DistilledArtifactType) -> str:
    if artifact_type == DistilledArtifactType.PREFERENCE:
        return "preference"
    if artifact_type == DistilledArtifactType.EPISODE_SUMMARY:
        return "episode_summary"
    if artifact_type == DistilledArtifactType.KNOWLEDGE_ASSET_CANDIDATE:
        return "knowledge_asset"
    return "fact"
