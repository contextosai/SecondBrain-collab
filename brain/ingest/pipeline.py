"""Seven-stage capture → normalization pipeline.

receive → persist → dedupe → classify → extract → write_vault → index

Each stage is a function.  ``process_capture()`` composes them.
Failures at any stage are recorded; the raw capture is never lost.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .artifact_store import ArtifactStore
from .capture_store import CaptureStore
from .classifier import classify_capture
from .cleaners import clean_capture_text
from .distillation import distill_capture
from .extractor import extract_structure
from .memory_writer import MemoryWriter
from .models import (
    CaptureStatus,
    NormalizedNote,
    NoteType,
    PromotionState,
    RawCapture,
    RoutingDecision,
)
from .pipeline_events import IngestObservation, PipelineEventEmitter, PipelineStage
from .routing import route_capture
from .vault_writer import write_note_to_vault

if TYPE_CHECKING:
    from brain.memory import MemoryStore
    from brain.state import EventLog, VectorStore

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Pipeline result
# ---------------------------------------------------------------------------


@dataclass
class PipelineResult:
    """Outcome of processing a single capture through the pipeline."""

    capture_id: str
    status: CaptureStatus
    note_id: str | None = None
    vault_path: str | None = None
    related_note_ids: list[str] = field(default_factory=list)
    related_vault_paths: list[str] = field(default_factory=list)
    routing_decision: RoutingDecision = RoutingDecision.RAW_ONLY
    promotion_state: PromotionState = PromotionState.NONE
    artifact_ids: list[str] = field(default_factory=list)
    open_loop_ids: list[str] = field(default_factory=list)
    error: str | None = None
    duplicate_of: str | None = None
    # Per-stage structured observations (timing, fields, failure). Populated
    # by ``process_capture`` via ``PipelineEventEmitter``; ``persist_capture``
    # leaves this empty.
    observations: list[IngestObservation] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------


def process_capture(
    capture: RawCapture,
    *,
    capture_store: CaptureStore,
    vault_root: Path,
    event_log: EventLog | None = None,
    vector_store: VectorStore | None = None,
    artifact_store: ArtifactStore | None = None,
    memory_store: MemoryStore | None = None,
    known_projects: list[str] | None = None,
    known_people: list[str] | None = None,
    entity_registry_path: str | None = None,
    start_from_persisted: bool = False,
) -> PipelineResult:
    """Run a capture through the full normalization pipeline.

    Stages:
    1. persist — store raw capture immediately
    2. dedupe  — skip if duplicate checksum
    3. classify — determine note type
    4. clean + extract + route
    5. distill/promote
    6. write   — create vault markdown
    7. index   — chunk + vectorize when allowed
    """

    result = PipelineResult(capture_id=capture.capture_id, status=CaptureStatus.RECEIVED)
    if artifact_store is None:
        artifact_store = ArtifactStore(capture_store.db_path)
    if memory_store is None:
        try:
            from brain.memory import MemoryStore

            memory_store = MemoryStore(capture_store.db_path)
        except Exception:
            memory_store = None

    memory_writer = MemoryWriter(memory_store) if memory_store is not None else None
    emitter = PipelineEventEmitter(event_log, capture)

    def _attach_observations() -> None:
        result.observations = emitter.observations()

    if start_from_persisted:
        result.status = CaptureStatus.PERSISTED
    else:
        with emitter.stage(
            PipelineStage.RECEIVED,
            user_intent=capture.user_intent.value,
        ):
            pass

    if not start_from_persisted:
        # --- Stage 1: dedupe (check before persist) ---
        is_duplicate = False
        try:
            with emitter.stage(PipelineStage.DEDUPED) as fields:
                if capture.checksum:
                    existing = capture_store.find_by_checksum(
                        capture.checksum,
                        exclude_capture_id=capture.capture_id,
                    )
                    if existing:
                        # Persist as duplicate for audit trail, then short-circuit.
                        capture.status = CaptureStatus.DUPLICATE
                        capture_store.save(capture)
                        result.status = CaptureStatus.DUPLICATE
                        result.duplicate_of = existing.capture_id
                        fields["duplicate_of"] = existing.capture_id
                        fields["is_duplicate"] = True
                        is_duplicate = True
        except Exception as exc:
            # Dedup failure is non-fatal — continue processing
            log.warning("Dedup check failed for %s: %s", capture.capture_id, exc)
        if is_duplicate:
            _attach_observations()
            return result

        # --- Stage 2: persist ---
        try:
            with emitter.stage(PipelineStage.PERSISTED):
                capture.status = CaptureStatus.PERSISTED
                capture_store.save(capture)
                result.status = CaptureStatus.PERSISTED
        except Exception as exc:
            outcome = _fail(result, capture, capture_store, event_log, "persist", exc)
            _attach_observations()
            return outcome

    # --- Stage 3: classify ---
    try:
        with emitter.stage(PipelineStage.CLASSIFIED) as fields:
            note_type = classify_capture(capture)
            capture_store.update_status(capture.capture_id, CaptureStatus.CLASSIFIED)
            result.status = CaptureStatus.CLASSIFIED
            fields["note_type"] = note_type.value
    except Exception as exc:
        outcome = _fail(result, capture, capture_store, event_log, "classify", exc)
        _attach_observations()
        return outcome

    # --- Stage 4: clean + extract + route ---
    try:
        with emitter.stage(PipelineStage.EXTRACTED) as fields:
            cleaned = clean_capture_text(capture.raw_text or "")
            if cleaned.text != (capture.raw_text or "").strip():
                capture.raw_text = cleaned.text
            structure = extract_structure(
                capture.raw_text or "",
                note_type=note_type,
                known_projects=known_projects,
                known_people=known_people,
                entity_registry_path=entity_registry_path,
            )
            routing = route_capture(
                capture,
                note_type=note_type,
                cleaned=cleaned,
                structure=structure,
            )
            capture.routing_decision = routing.decision
            capture.utility_score = routing.utility_score
            capture.trust_score = routing.trust_score
            capture.durability_score = routing.durability_score
            capture.novelty_score = routing.novelty_score
            capture.routing_reasons = list(routing.reasons)
            result.routing_decision = routing.decision
            capture_store.update_status(
                capture.capture_id,
                CaptureStatus.CLASSIFIED,
                routing_decision=routing.decision,
                promotion_state=PromotionState.NONE,
                utility_score=routing.utility_score,
                trust_score=routing.trust_score,
                durability_score=routing.durability_score,
                novelty_score=routing.novelty_score,
                routing_reasons=list(routing.reasons),
            )
            fields["routing_decision"] = routing.decision.value
            fields["utility_score"] = round(routing.utility_score, 3)
            fields["trust_score"] = round(routing.trust_score, 3)
            if routing.decision == RoutingDecision.DROP:
                result.status = CaptureStatus.NORMALIZED
                fields["dropped"] = True
        if result.routing_decision == RoutingDecision.DROP:
            _attach_observations()
            return result
    except Exception as exc:
        outcome = _fail(result, capture, capture_store, event_log, "extract", exc)
        _attach_observations()
        return outcome

    # --- Stage 5: distill/promote ---
    try:
        with emitter.stage(PipelineStage.DISTILLED) as fields:
            artifacts, open_loops, promotion_state = distill_capture(
                capture,
                structure=structure,
                artifact_store=artifact_store,
                memory_writer=memory_writer,
            )
            capture.promotion_state = promotion_state
            result.promotion_state = promotion_state
            result.artifact_ids = [artifact.artifact_id for artifact in artifacts]
            result.open_loop_ids = [item.open_loop_id for item in open_loops]
            capture_store.update_status(
                capture.capture_id,
                CaptureStatus.CLASSIFIED,
                promotion_state=promotion_state,
            )
            fields["artifact_count"] = len(artifacts)
            fields["open_loop_count"] = len(open_loops)
            fields["promotion_state"] = promotion_state.value
    except Exception as exc:
        outcome = _fail(result, capture, capture_store, event_log, "distill", exc)
        _attach_observations()
        return outcome

    # --- Stage 6: write vault ---
    try:
        with emitter.stage(PipelineStage.WRITTEN) as fields:
            note = _build_note(capture, note_type, structure)
            related_notes = _build_related_notes(note, structure)
            note.related_note_ids = [related.note_id for related in related_notes]

            written_notes = [note, *related_notes]
            written_paths = []
            for note_to_write in written_notes:
                written_paths.append(write_note_to_vault(note_to_write, vault_root))
            capture_store.update_status(
                capture.capture_id,
                CaptureStatus.NORMALIZED,
                note_id=note.note_id,
                vault_path=note.vault_path,
            )
            result.status = CaptureStatus.NORMALIZED
            result.note_id = note.note_id
            result.vault_path = note.vault_path
            result.related_note_ids = [related.note_id for related in related_notes]
            result.related_vault_paths = [
                related.vault_path for related in related_notes if related.vault_path
            ]
            fields["note_id"] = note.note_id
            fields["vault_path"] = note.vault_path
            fields["derived_note_count"] = len(related_notes)
    except Exception as exc:
        outcome = _fail(result, capture, capture_store, event_log, "write_vault", exc)
        _attach_observations()
        return outcome

    if memory_store is not None:
        try:
            _upsert_capture_source_evidence(
                memory_store,
                capture=capture,
                result=result,
                note_type=note_type,
                structure=structure,
            )
        except Exception as exc:
            log.warning("Source evidence capture failed for %s: %s", capture.capture_id, exc)

    # --- Stage 7: index ---
    should_index = capture.routing_decision in {
        RoutingDecision.DISTILL,
        RoutingDecision.PROMOTE,
    }
    try:
        with emitter.stage(PipelineStage.INDEXED) as fields:
            indexed_chunks = 0
            if vector_store is not None and should_index:
                for path in written_paths:
                    indexed_chunks += _index_vault_file(path, vector_store, event_log)
            final_status = CaptureStatus.INDEXED if should_index else CaptureStatus.NORMALIZED
            capture_store.update_status(capture.capture_id, final_status)
            result.status = final_status
            fields["indexed_note_count"] = len(written_paths) if should_index else 0
            fields["indexed_chunks"] = indexed_chunks
            fields["routing_decision"] = capture.routing_decision.value
    except Exception as exc:
        # Index failure is non-fatal — note is already in vault. Keep status
        # at NORMALIZED, but record the failure as a structured observation
        # so callers can surface it instead of guessing why no chunks landed.
        log.warning("Indexing failed for %s: %s", capture.capture_id, exc)
        emitter.record_failure(
            PipelineStage.INDEXED,
            exc,
            fields={
                "routing_decision": capture.routing_decision.value,
                "should_index": should_index,
            },
        )

    _attach_observations()
    return result


def persist_capture(
    capture: RawCapture,
    *,
    capture_store: CaptureStore,
    event_log: EventLog | None = None,
) -> PipelineResult:
    """Persist a capture immediately without full normalization."""
    result = PipelineResult(capture_id=capture.capture_id, status=CaptureStatus.RECEIVED)
    _emit_event(
        event_log,
        "capture.received",
        capture,
        extra={"user_intent": capture.user_intent.value},
    )
    try:
        if capture.checksum:
            existing = capture_store.find_by_checksum(
                capture.checksum,
                exclude_capture_id=capture.capture_id,
            )
            if existing:
                capture.status = CaptureStatus.DUPLICATE
                capture_store.save(capture)
                result.status = CaptureStatus.DUPLICATE
                result.duplicate_of = existing.capture_id
                _emit_event(
                    event_log,
                    "capture.duplicate",
                    capture,
                    extra={"duplicate_of": existing.capture_id},
                )
                return result
    except Exception as exc:
        log.warning("Deferred dedup check failed for %s: %s", capture.capture_id, exc)

    try:
        capture.status = CaptureStatus.PERSISTED
        capture_store.save(capture)
        result.status = CaptureStatus.PERSISTED
        _emit_event(event_log, "capture.persisted", capture)
        return result
    except Exception as exc:
        return _fail(result, capture, capture_store, event_log, "persist", exc)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_note(
    capture: RawCapture,
    note_type: NoteType,
    structure,
) -> NormalizedNote:
    """Build a NormalizedNote from capture + extracted structure."""
    title = capture.title_hint or structure.title or "Untitled"
    source_refs = []
    if capture.source_ref:
        source_refs.append(capture.source_ref)

    return NormalizedNote(
        note_type=note_type,
        title=title,
        summary=structure.summary,
        body_markdown=capture.raw_text or "",
        source_capture_id=capture.capture_id,
        source_refs=source_refs,
        project_ids=[capture.project_hint] if capture.project_hint else structure.projects,
        people=structure.people or capture.people_hint,
        topics=structure.topics,
        decisions=structure.decisions,
        action_items=structure.action_items,
        open_questions=structure.open_questions,
        tags=capture.tags,
    )


def _build_related_notes(note: NormalizedNote, structure) -> list[NormalizedNote]:
    """Build child notes derived from a meeting note's extracted structure."""
    if note.note_type != NoteType.MEETING:
        return []

    related_notes: list[NormalizedNote] = []
    for decision in structure.decisions:
        related_notes.append(
            NormalizedNote(
                note_type=NoteType.DECISION,
                title=_derived_title("Decision", decision),
                summary=decision,
                body_markdown=decision,
                source_capture_id=note.source_capture_id,
                source_refs=list(note.source_refs),
                related_note_ids=[note.note_id],
                project_ids=list(note.project_ids),
                people=list(note.people),
                topics=list(note.topics),
                tags=_derived_tags(note.tags, "decision"),
            )
        )

    for action_item in structure.action_items:
        related_notes.append(
            NormalizedNote(
                note_type=NoteType.TASK,
                title=_derived_title("Task", action_item),
                summary=action_item,
                body_markdown=f"- [ ] {action_item}",
                source_capture_id=note.source_capture_id,
                source_refs=list(note.source_refs),
                related_note_ids=[note.note_id],
                project_ids=list(note.project_ids),
                people=list(note.people),
                topics=list(note.topics),
                tags=_derived_tags(note.tags, "task"),
            )
        )

    return related_notes


def _derived_title(prefix: str, text: str, *, max_len: int = 72) -> str:
    """Create a readable title for a derived note."""
    cleaned = " ".join(text.split()).strip().rstrip(".")
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3].rstrip() + "..."
    return f"{prefix}: {cleaned}" if cleaned else prefix


def _derived_tags(tags: list[str], note_kind: str) -> list[str]:
    """Add a stable derived tag without duplicating user tags."""
    merged = list(tags)
    for extra_tag in (note_kind, "meeting-derived"):
        if extra_tag not in merged:
            merged.append(extra_tag)
    return merged


def _index_vault_file(
    vault_path: Path,
    vector_store: VectorStore,
    event_log: EventLog | None,
) -> int:
    """Parse + chunk + vectorize a vault file using existing infrastructure.

    Returns the number of chunks the vector store actually embedded
    (i.e., excluding chunks dedup-skipped by chunk_hash).
    """
    from brain.ingest.chunker import chunk_document
    from brain.ingest.parser import parse_file

    # Use configured chunking settings when available
    max_chunk_size = 1100
    overlap = 180
    try:
        from brain.config import get_settings

        settings = get_settings()
        max_chunk_size = settings.chunking.max_chunk_size
        overlap = settings.chunking.overlap
    except Exception:
        pass

    doc = parse_file(vault_path)
    chunks = chunk_document(doc, max_chunk_size=max_chunk_size, overlap=overlap)
    indexed = 0
    if chunks:
        added = vector_store.add_chunks(chunks)
        indexed = int(added) if added is not None else len(chunks)
    if event_log:
        event_log.log_ingest(
            path=str(vault_path),
            doc_type=doc.doc_type,
            chunk_count=len(chunks),
        )
    return indexed


def _upsert_capture_source_evidence(
    memory_store: MemoryStore,
    *,
    capture: RawCapture,
    result: PipelineResult,
    note_type: NoteType,
    structure,
) -> int:
    """Record verbatim capture snippets for recall without durable promotion."""
    from brain.memory import SourceEvidenceUnit
    from brain.memory.evidence import chunk_source_evidence, extract_source_evidence_entities

    text = (capture.raw_text or "").strip()
    if not text:
        return 0
    chunks = chunk_source_evidence(text, max_chars=1400, overlap=180)
    if not chunks:
        return 0

    source_ref = f"capture:{capture.capture_id}"
    source_created_at = (
        capture.captured_at.isoformat() if hasattr(capture.captured_at, "isoformat") else None
    )
    base_entities = [
        value
        for value in [
            capture.project_hint,
            *capture.people_hint,
            *getattr(structure, "projects", []),
            *getattr(structure, "people", []),
            *getattr(structure, "topics", []),
        ]
        if value
    ]
    count = 0
    for index, chunk in enumerate(chunks):
        anchor_base = result.vault_path or capture.source_ref or source_ref
        metadata = {
            "note_id": result.note_id,
            "vault_path": result.vault_path,
            "original_source_ref": capture.source_ref,
            "input_source_type": capture.source_type.value,
            "note_type": note_type.value,
            "routing_decision": capture.routing_decision.value,
            "promotion_state": capture.promotion_state.value,
            "artifact_ids": list(result.artifact_ids),
            "provenance": "source_evidence",
        }
        unit = SourceEvidenceUnit(
            evidence_id="",
            source_type="capture",
            source_ref=source_ref,
            anchor=f"{anchor_base}#chunk-{index}",
            content=chunk,
            content_hash="",
            chunk_index=index,
            chunk_count=len(chunks),
            artifact_id=result.artifact_ids[0] if result.artifact_ids else None,
            capture_id=capture.capture_id,
            entities=list(
                dict.fromkeys([*base_entities, *extract_source_evidence_entities(chunk)])
            ),
            metadata=metadata,
            source_created_at=source_created_at,
        )
        memory_store.source_evidence_upsert(unit)
        count += 1
    return count


def _emit_event(
    event_log: EventLog | None,
    event_type: str,
    capture: RawCapture,
    *,
    extra: dict | None = None,
) -> None:
    """Log a capture lifecycle event."""
    if event_log is None:
        return
    try:
        inputs = {"capture_id": capture.capture_id, "source_type": capture.source_type.value}
        if extra:
            inputs.update(extra)
        event_log.log_event(
            event_type=event_type,
            actor="capture_pipeline",
            inputs=inputs,
        )
    except Exception:
        pass  # Event logging must never block the pipeline


def _fail(
    result: PipelineResult,
    capture: RawCapture,
    capture_store: CaptureStore,
    event_log: EventLog | None,
    stage: str,
    exc: Exception,
) -> PipelineResult:
    """Record a pipeline failure."""
    error_msg = f"{stage}: {exc}"
    log.error("Capture %s failed at %s: %s", capture.capture_id, stage, exc)
    try:
        capture_store.update_status(
            capture.capture_id, CaptureStatus.FAILED, failure_reason=error_msg
        )
    except Exception:
        pass
    result.status = CaptureStatus.FAILED
    result.error = error_msg
    _emit_event(event_log, "capture.failed", capture, extra={"stage": stage, "error": str(exc)})
    return result
