"""SQLite persistence for segment-level context-refinery artifacts."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.db import get_connection

from .types import (
    ClassificationLabel,
    NormalizedSegment,
    PromotionRecord,
    RawArtifact,
    SegmentScore,
    SegmentType,
)


def _dict_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


class RefineryStore:
    """CRUD store for raw artifacts, normalized segments, scores, and promotions."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)

    def _conn(self):
        return get_connection(self.db_path, wal_mode=True)

    def add_raw_artifact(self, artifact: RawArtifact) -> RawArtifact:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO raw_artifacts (
                    artifact_id, source_type, source_uri, source_namespace, content_type,
                    title, author, created_at, updated_at, ingested_at, checksum,
                    sensitivity, language, extraction_status, session_id, trace_id,
                    parent_artifact_id, metadata_json, body_text, body_bytes_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    artifact.artifact_id,
                    artifact.source_type,
                    artifact.source_uri,
                    artifact.source_namespace,
                    artifact.content_type,
                    artifact.title,
                    artifact.author,
                    artifact.created_at,
                    artifact.updated_at,
                    artifact.ingested_at,
                    artifact.checksum,
                    artifact.sensitivity,
                    artifact.language,
                    artifact.extraction_status,
                    artifact.session_id,
                    artifact.trace_id,
                    artifact.parent_artifact_id,
                    json.dumps(artifact.metadata_json, ensure_ascii=True),
                    artifact.body_text,
                    artifact.body_bytes_path,
                ),
            )
        return artifact

    def get_raw_artifact(self, artifact_id: str) -> RawArtifact | None:
        with self._conn() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM raw_artifacts WHERE artifact_id = ? LIMIT 1",
                (artifact_id,),
            ).fetchone()
        if row is None:
            return None
        return self._artifact_from_row(row)

    def find_by_checksum(self, checksum: str) -> RawArtifact | None:
        with self._conn() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT * FROM raw_artifacts
                WHERE checksum = ?
                ORDER BY ingested_at DESC
                LIMIT 1
                """,
                (checksum,),
            ).fetchone()
        if row is None:
            return None
        return self._artifact_from_row(row)

    def list_raw_artifacts(self, *, limit: int = 100) -> list[RawArtifact]:
        with self._conn() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM raw_artifacts ORDER BY ingested_at DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        return [self._artifact_from_row(row) for row in rows]

    def replace_segments(
        self,
        artifact_id: str,
        segments: list[NormalizedSegment],
    ) -> list[NormalizedSegment]:
        with self._conn() as conn:
            conn.execute("DELETE FROM normalized_segments WHERE artifact_id = ?", (artifact_id,))
            for segment in segments:
                conn.execute(
                    """
                    INSERT INTO normalized_segments (
                        segment_id, artifact_id, segment_index, segment_type, heading_path,
                        speaker, start_offset, end_offset, normalized_text, raw_text,
                        tokens_estimate, language, quoted_fraction, boilerplate_fraction,
                        metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        segment.segment_id,
                        segment.artifact_id,
                        segment.segment_index,
                        segment.segment_type.value,
                        segment.heading_path,
                        segment.speaker,
                        segment.start_offset,
                        segment.end_offset,
                        segment.normalized_text,
                        segment.raw_text,
                        segment.tokens_estimate,
                        segment.language,
                        float(segment.quoted_fraction),
                        float(segment.boilerplate_fraction),
                        json.dumps(segment.metadata_json, ensure_ascii=True),
                    ),
                )
        return segments

    def list_segments(
        self,
        *,
        artifact_id: str | None = None,
        segment_type: SegmentType | None = None,
        limit: int = 500,
    ) -> list[NormalizedSegment]:
        clauses: list[str] = []
        params: list[Any] = []
        if artifact_id:
            clauses.append("artifact_id = ?")
            params.append(artifact_id)
        if segment_type:
            clauses.append("segment_type = ?")
            params.append(segment_type.value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        with self._conn() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT * FROM normalized_segments
                {where}
                ORDER BY artifact_id ASC, segment_index ASC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [self._segment_from_row(row) for row in rows]

    def replace_scores(
        self,
        artifact_id: str,
        scores: list[SegmentScore],
    ) -> list[SegmentScore]:
        segment_ids = [score.segment_id for score in scores]
        with self._conn() as conn:
            if segment_ids:
                placeholders = ", ".join("?" for _ in segment_ids)
                conn.execute(
                    f"DELETE FROM segment_scores WHERE segment_id IN ({placeholders})",
                    tuple(segment_ids),
                )
            else:
                conn.execute(
                    """
                    DELETE FROM segment_scores
                    WHERE segment_id IN (
                        SELECT segment_id FROM normalized_segments WHERE artifact_id = ?
                    )
                    """,
                    (artifact_id,),
                )
            for score in scores:
                conn.execute(
                    """
                    INSERT INTO segment_scores (
                        segment_id, signal_score, specificity_score, durability_score,
                        actionability_score, authority_score, freshness_score,
                        redundancy_score, noise_score, evidence_score, utility_score,
                        classification_label, scoring_version, reasoning_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        score.segment_id,
                        float(score.signal_score),
                        float(score.specificity_score),
                        float(score.durability_score),
                        float(score.actionability_score),
                        float(score.authority_score),
                        float(score.freshness_score),
                        float(score.redundancy_score),
                        float(score.noise_score),
                        float(score.evidence_score),
                        float(score.utility_score),
                        score.classification_label.value,
                        score.scoring_version,
                        json.dumps(score.reasoning_json, ensure_ascii=True),
                    ),
                )
        return scores

    def list_scores(
        self,
        *,
        artifact_id: str | None = None,
        classification_label: ClassificationLabel | None = None,
        min_utility: float | None = None,
        max_noise: float | None = None,
        limit: int = 500,
    ) -> list[SegmentScore]:
        clauses: list[str] = []
        params: list[Any] = []
        if artifact_id:
            clauses.append(
                "segment_id IN (SELECT segment_id FROM normalized_segments WHERE artifact_id = ?)"
            )
            params.append(artifact_id)
        if classification_label:
            clauses.append("classification_label = ?")
            params.append(classification_label.value)
        if min_utility is not None:
            clauses.append("utility_score >= ?")
            params.append(float(min_utility))
        if max_noise is not None:
            clauses.append("noise_score <= ?")
            params.append(float(max_noise))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        with self._conn() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT * FROM segment_scores
                {where}
                ORDER BY utility_score DESC, signal_score DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [self._score_from_row(row) for row in rows]

    def add_promotion_records(self, records: list[PromotionRecord]) -> list[PromotionRecord]:
        with self._conn() as conn:
            for record in records:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO promotion_records (
                        promotion_id, segment_id, promotion_type, status,
                        confidence, created_at, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.promotion_id,
                        record.segment_id,
                        record.promotion_type,
                        record.status,
                        record.confidence,
                        record.created_at,
                        json.dumps(record.metadata_json, ensure_ascii=True),
                    ),
                )
        return records

    def list_promotion_records(
        self,
        *,
        artifact_id: str | None = None,
        limit: int = 200,
    ) -> list[PromotionRecord]:
        where = ""
        params: list[Any] = []
        if artifact_id:
            where = "WHERE segment_id IN (SELECT segment_id FROM normalized_segments WHERE artifact_id = ?)"  # noqa: E501
            params.append(artifact_id)
        params.append(max(1, int(limit)))
        with self._conn() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT * FROM promotion_records
                {where}
                ORDER BY created_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [self._promotion_from_row(row) for row in rows]

    def stats(self, *, noise_threshold: float = 0.72) -> dict[str, Any]:
        with self._conn() as conn:
            source_rows = conn.execute(
                """
                SELECT source_type, COUNT(*) FROM raw_artifacts
                GROUP BY source_type
                ORDER BY COUNT(*) DESC, source_type ASC
                """
            ).fetchall()
            classification_rows = conn.execute(
                """
                SELECT classification_label, COUNT(*) FROM segment_scores
                GROUP BY classification_label
                ORDER BY COUNT(*) DESC, classification_label ASC
                """
            ).fetchall()
            promotion_rows = conn.execute(
                """
                SELECT promotion_type, COUNT(*) FROM promotion_records
                GROUP BY promotion_type
                ORDER BY COUNT(*) DESC, promotion_type ASC
                """
            ).fetchall()
            promotion_status_rows = conn.execute(
                """
                SELECT status, COUNT(*) FROM promotion_records
                GROUP BY status
                ORDER BY COUNT(*) DESC, status ASC
                """
            ).fetchall()
            utility_band_rows = conn.execute(
                """
                SELECT
                    CASE
                        WHEN utility_score >= 0.75 THEN 'high'
                        WHEN utility_score >= 0.45 THEN 'medium'
                        ELSE 'low'
                    END AS utility_band,
                    COUNT(*)
                FROM segment_scores
                GROUP BY utility_band
                ORDER BY COUNT(*) DESC, utility_band ASC
                """
            ).fetchall()
            duplicate_rows = conn.execute(
                """
                SELECT COUNT(*) FROM (
                    SELECT checksum FROM raw_artifacts
                    WHERE checksum IS NOT NULL
                    GROUP BY checksum
                    HAVING COUNT(*) > 1
                )
                """
            ).fetchone()
            quarantine_rows = conn.execute(
                """
                SELECT COUNT(*) FROM segment_scores
                WHERE classification_label IN (?, ?) OR noise_score >= ?
                """,
                (
                    ClassificationLabel.DISCARD.value,
                    ClassificationLabel.ARCHIVE_ONLY.value,
                    float(noise_threshold),
                ),
            ).fetchone()
            high_signal_rows = conn.execute(
                """
                SELECT COUNT(*) FROM segment_scores
                WHERE classification_label IN (?, ?, ?, ?, ?)
                """,
                (
                    ClassificationLabel.PROMOTE_TO_FACT.value,
                    ClassificationLabel.PROMOTE_TO_DECISION.value,
                    ClassificationLabel.PROMOTE_TO_OPEN_LOOP.value,
                    ClassificationLabel.PROMOTE_TO_WORKFLOW_ASSET.value,
                    ClassificationLabel.PROMOTE_TO_PROFILE_MEMORY.value,
                ),
            ).fetchone()
            artifact_rows = conn.execute(
                """
                SELECT
                    raw_artifacts.artifact_id,
                    raw_artifacts.source_type,
                    COALESCE(raw_artifacts.title, raw_artifacts.source_uri, raw_artifacts.artifact_id) AS label,
                    COUNT(DISTINCT normalized_segments.segment_id) AS segment_count,
                    COUNT(DISTINCT promotion_records.promotion_id) AS promotion_count,
                    SUM(
                        CASE
                            WHEN segment_scores.classification_label IN (?, ?, ?, ?, ?) THEN 1
                            ELSE 0
                        END
                    ) AS high_signal_segment_count,
                    SUM(
                        CASE
                            WHEN segment_scores.classification_label IN (?, ?) OR segment_scores.noise_score >= ? THEN 1
                            ELSE 0
                        END
                    ) AS quarantine_segment_count
                FROM raw_artifacts
                LEFT JOIN normalized_segments
                    ON normalized_segments.artifact_id = raw_artifacts.artifact_id
                LEFT JOIN segment_scores
                    ON segment_scores.segment_id = normalized_segments.segment_id
                LEFT JOIN promotion_records
                    ON promotion_records.segment_id = normalized_segments.segment_id
                GROUP BY raw_artifacts.artifact_id, raw_artifacts.source_type, label
                ORDER BY promotion_count DESC, high_signal_segment_count DESC, segment_count DESC, label ASC
                LIMIT 10
                """,  # noqa: E501
                (
                    ClassificationLabel.PROMOTE_TO_FACT.value,
                    ClassificationLabel.PROMOTE_TO_DECISION.value,
                    ClassificationLabel.PROMOTE_TO_OPEN_LOOP.value,
                    ClassificationLabel.PROMOTE_TO_WORKFLOW_ASSET.value,
                    ClassificationLabel.PROMOTE_TO_PROFILE_MEMORY.value,
                    ClassificationLabel.DISCARD.value,
                    ClassificationLabel.ARCHIVE_ONLY.value,
                    float(noise_threshold),
                ),
            ).fetchall()
            counts = {
                "raw_artifacts": conn.execute("SELECT COUNT(*) FROM raw_artifacts").fetchone()[0],
                "normalized_segments": conn.execute(
                    "SELECT COUNT(*) FROM normalized_segments"
                ).fetchone()[0],
                "segment_scores": conn.execute("SELECT COUNT(*) FROM segment_scores").fetchone()[0],
                "promotion_records": conn.execute(
                    "SELECT COUNT(*) FROM promotion_records"
                ).fetchone()[0],
                "high_signal_segments": int(high_signal_rows[0] if high_signal_rows else 0),
                "quarantine_candidates": int(quarantine_rows[0] if quarantine_rows else 0),
            }
        return {
            "counts": counts,
            "by_source": {row[0]: row[1] for row in source_rows},
            "by_classification": {row[0]: row[1] for row in classification_rows},
            "by_promotion_type": {row[0]: row[1] for row in promotion_rows},
            "by_promotion_status": {row[0]: row[1] for row in promotion_status_rows},
            "by_utility_band": {row[0]: row[1] for row in utility_band_rows},
            "duplicate_checksum_groups": int(duplicate_rows[0] if duplicate_rows else 0),
            "noise_threshold_quarantine": float(noise_threshold),
            "top_artifacts": [
                {
                    "artifact_id": str(row[0]),
                    "source_type": str(row[1]),
                    "label": str(row[2]),
                    "segment_count": int(row[3] or 0),
                    "promotion_count": int(row[4] or 0),
                    "high_signal_segment_count": int(row[5] or 0),
                    "quarantine_segment_count": int(row[6] or 0),
                }
                for row in artifact_rows
            ],
        }

    def quarantine_segments(
        self,
        *,
        artifact_id: str | None = None,
        noise_threshold: float = 0.72,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses = [
            "(segment_scores.classification_label IN (?, ?) OR segment_scores.noise_score >= ?)"
        ]
        params: list[Any] = [
            ClassificationLabel.DISCARD.value,
            ClassificationLabel.ARCHIVE_ONLY.value,
            float(noise_threshold),
        ]
        if artifact_id:
            clauses.append("normalized_segments.artifact_id = ?")
            params.append(artifact_id)
        params.append(max(1, int(limit)))
        with self._conn() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT normalized_segments.*, segment_scores.utility_score,
                       segment_scores.noise_score, segment_scores.classification_label
                FROM normalized_segments
                JOIN segment_scores ON segment_scores.segment_id = normalized_segments.segment_id
                WHERE {" AND ".join(clauses)}
                ORDER BY segment_scores.noise_score DESC, segment_scores.utility_score ASC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [_dict_from_row(row) for row in rows]

    @staticmethod
    def _artifact_from_row(row: sqlite3.Row) -> RawArtifact:
        return RawArtifact(
            artifact_id=str(row["artifact_id"]),
            source_type=str(row["source_type"]),
            source_uri=row["source_uri"],
            source_namespace=row["source_namespace"],
            content_type=row["content_type"],
            title=row["title"],
            author=row["author"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            ingested_at=str(row["ingested_at"]),
            checksum=row["checksum"],
            session_id=row["session_id"],
            trace_id=row["trace_id"],
            sensitivity=row["sensitivity"],
            language=row["language"],
            extraction_status=str(row["extraction_status"] or "received"),
            metadata_json=json.loads(row["metadata_json"] or "{}"),
            body_text=row["body_text"],
            body_bytes_path=row["body_bytes_path"],
            parent_artifact_id=row["parent_artifact_id"],
        )

    @staticmethod
    def _segment_from_row(row: sqlite3.Row) -> NormalizedSegment:
        return NormalizedSegment(
            segment_id=str(row["segment_id"]),
            artifact_id=str(row["artifact_id"]),
            segment_index=int(row["segment_index"]),
            segment_type=SegmentType(str(row["segment_type"])),
            heading_path=row["heading_path"],
            speaker=row["speaker"],
            start_offset=int(row["start_offset"] or 0),
            end_offset=int(row["end_offset"] or 0),
            normalized_text=str(row["normalized_text"]),
            raw_text=row["raw_text"],
            tokens_estimate=int(row["tokens_estimate"] or 0),
            language=row["language"],
            quoted_fraction=float(row["quoted_fraction"] or 0.0),
            boilerplate_fraction=float(row["boilerplate_fraction"] or 0.0),
            metadata_json=json.loads(row["metadata_json"] or "{}"),
        )

    @staticmethod
    def _score_from_row(row: sqlite3.Row) -> SegmentScore:
        return SegmentScore(
            segment_id=str(row["segment_id"]),
            signal_score=float(row["signal_score"]),
            specificity_score=float(row["specificity_score"]),
            durability_score=float(row["durability_score"]),
            actionability_score=float(row["actionability_score"]),
            authority_score=float(row["authority_score"]),
            freshness_score=float(row["freshness_score"]),
            redundancy_score=float(row["redundancy_score"]),
            noise_score=float(row["noise_score"]),
            evidence_score=float(row["evidence_score"]),
            utility_score=float(row["utility_score"]),
            classification_label=ClassificationLabel(str(row["classification_label"])),
            scoring_version=str(row["scoring_version"]),
            reasoning_json=json.loads(row["reasoning_json"] or "{}"),
        )

    @staticmethod
    def _promotion_from_row(row: sqlite3.Row) -> PromotionRecord:
        return PromotionRecord(
            promotion_id=str(row["promotion_id"]),
            segment_id=str(row["segment_id"]),
            promotion_type=str(row["promotion_type"]),
            status=str(row["status"]),
            confidence=float(row["confidence"]) if row["confidence"] is not None else None,
            created_at=str(row["created_at"]),
            metadata_json=json.loads(row["metadata_json"] or "{}"),
        )
