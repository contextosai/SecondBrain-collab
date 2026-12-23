"""Orchestration layer for the segment-level context refinery."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from brain.config import IngestSettings, PromotionSettings, ScoringSettings
from brain.providers.base import LLMProvider

from .adapters.file_import import capture_from_file, collect_files
from .contract_validator import RefineryContractValidator
from .normalizer import detect_repeated_footer_lines
from .promoter import PromotionSummary, SegmentPromoter
from .refinery_store import RefineryStore
from .scorer import SegmentScorer
from .segmenter import Segmenter
from .types import NormalizedSegment, RawArtifact, SegmentScore


def _artifact_id(path: Path, checksum: str) -> str:
    digest = hashlib.sha1(f"{path.resolve()}::{checksum}".encode("utf-8")).hexdigest()[:16]
    return f"artifact_{digest}"


@dataclass
class AddSummary:
    added: list[RawArtifact]
    deduped: list[RawArtifact]
    selected: list[RawArtifact] | None = None


class ContextRefineryService:
    """Incremental add/normalize/score/promote pipeline."""

    def __init__(
        self,
        db_path: Path,
        *,
        ingest_settings: IngestSettings,
        scoring_settings: ScoringSettings,
        promotion_settings: PromotionSettings,
        llm_provider: LLMProvider | None = None,
    ) -> None:
        self.store = RefineryStore(db_path)
        self.validator = RefineryContractValidator()
        self.segmenter = Segmenter()
        self.scorer = SegmentScorer(scoring_settings, llm_provider=llm_provider)
        self.promoter = SegmentPromoter(
            db_path,
            settings=promotion_settings,
            validator=self.validator,
        )
        self.ingest_settings = ingest_settings
        self.scoring_settings = scoring_settings

    def add_path(self, path_or_uri: str, *, recursive: bool = True) -> AddSummary:
        path = Path(path_or_uri).expanduser()
        if not path.exists():
            raise FileNotFoundError(f"Path does not exist: {path}")
        files = collect_files(
            path,
            recursive=recursive,
            supported_extensions=tuple(self.ingest_settings.supported_extensions),
            skip_hidden=self.ingest_settings.skip_hidden,
        )
        added: list[RawArtifact] = []
        deduped: list[RawArtifact] = []
        for file_path in files:
            capture = capture_from_file(file_path)
            checksum = capture.checksum or ""
            existing = (
                self.store.find_by_checksum(checksum)
                if checksum and self.ingest_settings.enable_dedupe
                else None
            )
            if existing is not None:
                deduped.append(existing)
                continue
            stat = file_path.stat()
            raw_artifact = RawArtifact(
                artifact_id=_artifact_id(file_path, checksum or file_path.as_posix()),
                source_type=capture.source_type.value,
                source_uri=str(file_path),
                source_namespace=capture.project_hint,
                content_type=capture.mime_type,
                title=capture.title_hint,
                created_at=None,
                updated_at=None,
                checksum=checksum,
                metadata_json={
                    **capture.metadata,
                    "file_size": stat.st_size,
                    "repeated_footer_lines": sorted(
                        detect_repeated_footer_lines(capture.raw_text or "")
                    ),
                },
                body_text=capture.raw_text or "",
            )
            self.validator.validate_raw_artifact(raw_artifact)
            self.store.add_raw_artifact(raw_artifact)
            added.append(raw_artifact)
        return AddSummary(added=added, deduped=deduped, selected=list(added))

    def reprocess_path(
        self,
        path_or_uri: str,
        *,
        recursive: bool = True,
        min_utility: float | None = None,
        dry_run: bool = False,
    ) -> tuple[
        AddSummary,
        dict[str, list[NormalizedSegment]],
        dict[str, list[SegmentScore]],
        dict[str, PromotionSummary],
    ]:
        path = Path(path_or_uri).expanduser()
        if not path.exists():
            raise FileNotFoundError(f"Path does not exist: {path}")
        files = collect_files(
            path,
            recursive=recursive,
            supported_extensions=tuple(self.ingest_settings.supported_extensions),
            skip_hidden=self.ingest_settings.skip_hidden,
        )
        added: list[RawArtifact] = []
        deduped: list[RawArtifact] = []
        selected: list[RawArtifact] = []
        for file_path in files:
            capture = capture_from_file(file_path)
            checksum = capture.checksum or ""
            artifact = (
                self.store.find_by_checksum(checksum)
                if checksum and self.ingest_settings.enable_dedupe
                else None
            )
            if artifact is None:
                stat = file_path.stat()
                artifact = RawArtifact(
                    artifact_id=_artifact_id(file_path, checksum or file_path.as_posix()),
                    source_type=capture.source_type.value,
                    source_uri=str(file_path),
                    source_namespace=capture.project_hint,
                    content_type=capture.mime_type,
                    title=capture.title_hint,
                    created_at=None,
                    updated_at=None,
                    checksum=checksum,
                    metadata_json={
                        **capture.metadata,
                        "file_size": stat.st_size,
                        "repeated_footer_lines": sorted(
                            detect_repeated_footer_lines(capture.raw_text or "")
                        ),
                    },
                    body_text=capture.raw_text or "",
                )
                self.validator.validate_raw_artifact(artifact)
                self.store.add_raw_artifact(artifact)
                added.append(artifact)
            else:
                deduped.append(artifact)
            selected.append(artifact)
        artifact_ids = [artifact.artifact_id for artifact in selected]
        normalized = self.normalize(artifact_ids=artifact_ids, limit=len(artifact_ids) or 1)
        scored = self.score(artifact_ids=artifact_ids, limit=len(artifact_ids) or 1)
        promoted = self.promote(
            artifact_ids=artifact_ids,
            min_utility=min_utility,
            limit=len(artifact_ids) or 1,
            dry_run=dry_run,
        )
        return (
            AddSummary(added=added, deduped=deduped, selected=selected),
            normalized,
            scored,
            promoted,
        )

    def normalize(
        self,
        *,
        artifact_ids: list[str] | None = None,
        limit: int = 50,
    ) -> dict[str, list[NormalizedSegment]]:
        artifacts = self._select_artifacts(artifact_ids=artifact_ids, limit=limit)
        out: dict[str, list[NormalizedSegment]] = {}
        for artifact in artifacts:
            segments = self.segmenter.segment(artifact)
            for segment in segments:
                self.validator.validate_segment(segment)
            self.store.replace_segments(artifact.artifact_id, segments)
            out[artifact.artifact_id] = segments
        return out

    def score(
        self,
        *,
        artifact_ids: list[str] | None = None,
        limit: int = 50,
    ) -> dict[str, list[SegmentScore]]:
        artifacts = self._select_artifacts(artifact_ids=artifact_ids, limit=limit)
        out: dict[str, list[SegmentScore]] = {}
        for artifact in artifacts:
            segments = self.store.list_segments(artifact_id=artifact.artifact_id, limit=500)
            if not segments:
                segments = self.segmenter.segment(artifact)
                for segment in segments:
                    self.validator.validate_segment(segment)
                self.store.replace_segments(artifact.artifact_id, segments)
            scores = self.scorer.score(artifact, segments)
            for score in scores:
                self.validator.validate_score(score)
            self.store.replace_scores(artifact.artifact_id, scores)
            out[artifact.artifact_id] = scores
        return out

    def promote(
        self,
        *,
        artifact_ids: list[str] | None = None,
        min_utility: float | None = None,
        limit: int = 50,
        dry_run: bool = False,
    ) -> dict[str, PromotionSummary]:
        artifacts = self._select_artifacts(artifact_ids=artifact_ids, limit=limit)
        threshold = (
            self.scoring_settings.utility_threshold_search
            if min_utility is None
            else float(min_utility)
        )
        out: dict[str, PromotionSummary] = {}
        for artifact in artifacts:
            segments = self.store.list_segments(artifact_id=artifact.artifact_id, limit=500)
            if not segments:
                continue
            scores = self.store.list_scores(artifact_id=artifact.artifact_id, limit=500)
            if not scores:
                scores = self.scorer.score(artifact, segments)
                for score in scores:
                    self.validator.validate_score(score)
                self.store.replace_scores(artifact.artifact_id, scores)
            summary = self.promoter.promote(
                artifact,
                segments,
                scores,
                min_utility=threshold,
                dry_run=dry_run,
            )
            if summary.promotion_records and not dry_run:
                for record in summary.promotion_records:
                    self.validator.validate_promotion_record(record)
                self.store.add_promotion_records(summary.promotion_records)
            out[artifact.artifact_id] = summary
        return out

    def pipeline(
        self,
        path_or_uri: str,
        *,
        recursive: bool = True,
        min_utility: float | None = None,
        dry_run: bool = False,
    ) -> tuple[
        AddSummary,
        dict[str, list[NormalizedSegment]],
        dict[str, list[SegmentScore]],
        dict[str, PromotionSummary],
    ]:
        add_summary = self.add_path(path_or_uri, recursive=recursive)
        artifact_ids = [artifact.artifact_id for artifact in add_summary.added]
        normalized = self.normalize(artifact_ids=artifact_ids, limit=len(artifact_ids) or 1)
        scored = self.score(artifact_ids=artifact_ids, limit=len(artifact_ids) or 1)
        promoted = self.promote(
            artifact_ids=artifact_ids,
            min_utility=min_utility,
            limit=len(artifact_ids) or 1,
            dry_run=dry_run,
        )
        return add_summary, normalized, scored, promoted

    def stats(self) -> dict[str, object]:
        return self.store.stats(noise_threshold=self.scoring_settings.noise_threshold_quarantine)

    def quarantine(
        self,
        *,
        artifact_ids: list[str] | None = None,
        limit: int = 50,
    ) -> list[dict]:
        if artifact_ids:
            items: list[dict] = []
            for artifact_id in artifact_ids:
                items.extend(
                    self.store.quarantine_segments(
                        artifact_id=artifact_id,
                        limit=limit,
                        noise_threshold=self.scoring_settings.noise_threshold_quarantine,
                    )
                )
            if items:
                return items[:limit]
        return self.store.quarantine_segments(
            limit=limit,
            noise_threshold=self.scoring_settings.noise_threshold_quarantine,
        )

    def inspect_artifact(
        self,
        artifact_id: str,
        *,
        segment_limit: int = 100,
    ) -> dict[str, object] | None:
        artifact = self.store.get_raw_artifact(artifact_id)
        if artifact is None:
            return None
        segments = self.store.list_segments(artifact_id=artifact_id, limit=segment_limit)
        scores = self.store.list_scores(artifact_id=artifact_id, limit=segment_limit)
        promotions = self.store.list_promotion_records(artifact_id=artifact_id, limit=segment_limit)
        score_by_segment = {score.segment_id: score for score in scores}
        promotion_counts: dict[str, int] = {}
        for record in promotions:
            promotion_counts[record.promotion_type] = (
                promotion_counts.get(record.promotion_type, 0) + 1
            )
        return {
            "artifact": artifact.model_dump(mode="json"),
            "summary": {
                "segment_count": len(segments),
                "scored_segment_count": len(scores),
                "promotion_record_count": len(promotions),
                "classification_counts": self._counts_by_key(
                    [score.classification_label.value for score in scores]
                ),
                "promotion_type_counts": promotion_counts,
            },
            "segments": [segment.model_dump(mode="json") for segment in segments],
            "scores": [score.model_dump(mode="json") for score in scores],
            "promotion_records": [record.model_dump(mode="json") for record in promotions],
            "joined_segments": [
                {
                    "segment": segment.model_dump(mode="json"),
                    "score": (
                        score_by_segment[segment.segment_id].model_dump(mode="json")
                        if segment.segment_id in score_by_segment
                        else None
                    ),
                    "explanation": (
                        self._explain_segment(score_by_segment[segment.segment_id])
                        if segment.segment_id in score_by_segment
                        else None
                    ),
                    "promotion_records": [
                        record.model_dump(mode="json")
                        for record in promotions
                        if record.segment_id == segment.segment_id
                    ],
                }
                for segment in segments
            ],
        }

    def _select_artifacts(
        self,
        *,
        artifact_ids: list[str] | None,
        limit: int,
    ) -> list[RawArtifact]:
        if artifact_ids:
            artifacts: list[RawArtifact] = []
            for artifact_id in artifact_ids:
                artifact = self.store.get_raw_artifact(artifact_id)
                if artifact is not None:
                    artifacts.append(artifact)
            return artifacts
        return self.store.list_raw_artifacts(limit=limit)

    @staticmethod
    def _counts_by_key(values: list[str]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for value in values:
            counts[value] = counts.get(value, 0) + 1
        return counts

    def _explain_segment(self, score: SegmentScore) -> dict[str, object]:
        reasoning = score.reasoning_json or {}
        signals: list[str] = []
        blockers: list[str] = []
        summary_suffix = ""

        segment_type = str(reasoning.get("segment_type") or "")
        if segment_type in {"command_block", "config_block"}:
            signals.append("structured command/config segment")
        elif segment_type == "action_item":
            signals.append("explicit action item")
        elif segment_type == "decision_candidate":
            signals.append("decision-like language")

        if score.durability_score >= 0.55:
            signals.append("durable or reusable content")
        if score.actionability_score >= 0.55:
            signals.append("actionable instructions or task signal")
        if score.specificity_score >= 0.55:
            signals.append("specific entities, paths, or concrete details")
        if score.evidence_score >= 0.55:
            signals.append("grounded by paths, numbers, or source detail")

        if int(reasoning.get("path_like_terms") or 0) > 0:
            signals.append("contains path-like terms")
        if int(reasoning.get("numeric_like_terms") or 0) > 0:
            signals.append("contains numeric/version detail")

        if score.noise_score >= self.scoring_settings.noise_threshold_quarantine:
            blockers.append("noise exceeds quarantine threshold")
        elif score.noise_score >= 0.45:
            blockers.append("high noise or filler content")

        if score.redundancy_score >= 0.45:
            blockers.append("high overlap with other segments")
        if score.utility_score < self.scoring_settings.utility_threshold_search:
            blockers.append("utility below search threshold")
        elif score.utility_score < self.scoring_settings.utility_threshold_promote:
            blockers.append("useful for search but below promotion threshold")

        llm_rerank = reasoning.get("llm_rerank")
        if isinstance(llm_rerank, dict):
            if llm_rerank.get("applied") is True:
                summary_suffix = ", llm reranked"
                signals.extend(
                    f"llm: {value}"
                    for value in llm_rerank.get("signals", [])
                    if str(value or "").strip()
                )
                blockers.extend(
                    f"llm: {value}"
                    for value in llm_rerank.get("blockers", [])
                    if str(value or "").strip()
                )
            elif llm_rerank.get("reason") == "low_confidence":
                blockers.append("llm rerank declined to override with enough confidence")

        signals = list(dict.fromkeys(signals))
        blockers = list(dict.fromkeys(blockers))
        summary = (
            f"{score.classification_label.value} "
            f"(utility={score.utility_score:.2f}, noise={score.noise_score:.2f}{summary_suffix})"
        )
        return {
            "summary": summary,
            "signals": signals,
            "blockers": blockers,
            "thresholds": {
                "utility_search": self.scoring_settings.utility_threshold_search,
                "utility_promote": self.scoring_settings.utility_threshold_promote,
                "noise_quarantine": self.scoring_settings.noise_threshold_quarantine,
            },
        }
