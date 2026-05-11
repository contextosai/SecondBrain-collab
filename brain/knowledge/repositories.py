"""SQLite repositories for promoted fact/workflow/evidence records."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.db import get_connection

from .facts import FactRecord
from .provenance import EvidenceLink
from .workflows import WorkflowAsset


def _hash_id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha1("::".join(parts).encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}"


class FactRepository:
    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)

    def upsert(self, record: FactRecord) -> FactRecord:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO facts (
                    fact_id, namespace, subject, predicate, object_text, canonical_text,
                    confidence, validity_start, validity_end, last_verified_at, superseded_by,
                    source_priority, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(fact_id) DO UPDATE SET
                    namespace=excluded.namespace,
                    subject=excluded.subject,
                    predicate=excluded.predicate,
                    object_text=excluded.object_text,
                    canonical_text=excluded.canonical_text,
                    confidence=excluded.confidence,
                    validity_start=excluded.validity_start,
                    validity_end=excluded.validity_end,
                    last_verified_at=excluded.last_verified_at,
                    superseded_by=excluded.superseded_by,
                    source_priority=excluded.source_priority,
                    metadata_json=excluded.metadata_json
                """,
                (
                    record.fact_id,
                    record.namespace,
                    record.subject,
                    record.predicate,
                    record.object_text,
                    record.canonical_text,
                    record.confidence,
                    record.validity_start,
                    record.validity_end,
                    record.last_verified_at,
                    record.superseded_by,
                    record.source_priority,
                    json.dumps(record.metadata_json),
                ),
            )
        return record

    def search(self, query: str, *, limit: int = 10) -> list[FactRecord]:
        tokens = [token for token in query.lower().split() if len(token) > 2]
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT * FROM facts
                ORDER BY COALESCE(source_priority, 0.0) DESC, COALESCE(confidence, 0.0) DESC
                LIMIT 300
                """
            ).fetchall()
        out: list[tuple[float, FactRecord]] = []
        for row in rows:
            text = f"{row['subject']} {row['predicate']} {row['object_text']} {row['canonical_text']}".lower()  # noqa: E501
            score = sum(1 for token in tokens if token in text)
            if tokens and score == 0:
                continue
            out.append(
                (
                    float(score or 1),
                    FactRecord(
                        fact_id=str(row["fact_id"]),
                        namespace=row["namespace"],
                        subject=str(row["subject"]),
                        predicate=str(row["predicate"]),
                        object_text=str(row["object_text"]),
                        canonical_text=str(row["canonical_text"]),
                        confidence=float(row["confidence"] or 0.0),
                        validity_start=row["validity_start"],
                        validity_end=row["validity_end"],
                        last_verified_at=row["last_verified_at"],
                        superseded_by=row["superseded_by"],
                        source_priority=float(row["source_priority"] or 0.0),
                        metadata_json=json.loads(row["metadata_json"] or "{}"),
                    ),
                )
            )
        out.sort(key=lambda item: (-item[0], -item[1].source_priority, -item[1].confidence))
        return [record for _, record in out[:limit]]

    def get(self, fact_id: str) -> FactRecord | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM facts WHERE fact_id = ? LIMIT 1", (fact_id,)
            ).fetchone()
        if row is None:
            return None
        return FactRecord(
            fact_id=str(row["fact_id"]),
            namespace=row["namespace"],
            subject=str(row["subject"]),
            predicate=str(row["predicate"]),
            object_text=str(row["object_text"]),
            canonical_text=str(row["canonical_text"]),
            confidence=float(row["confidence"] or 0.0),
            validity_start=row["validity_start"],
            validity_end=row["validity_end"],
            last_verified_at=row["last_verified_at"],
            superseded_by=row["superseded_by"],
            source_priority=float(row["source_priority"] or 0.0),
            metadata_json=json.loads(row["metadata_json"] or "{}"),
        )


class WorkflowRepository:
    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)

    def upsert(self, asset: WorkflowAsset) -> WorkflowAsset:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO workflow_assets (
                    workflow_id, title, workflow_type, trigger_patterns_json, steps_markdown,
                    steps_json, prerequisites_json, expected_outputs_json, confidence,
                    validity_start, validity_end, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(workflow_id) DO UPDATE SET
                    title=excluded.title,
                    workflow_type=excluded.workflow_type,
                    trigger_patterns_json=excluded.trigger_patterns_json,
                    steps_markdown=excluded.steps_markdown,
                    steps_json=excluded.steps_json,
                    prerequisites_json=excluded.prerequisites_json,
                    expected_outputs_json=excluded.expected_outputs_json,
                    confidence=excluded.confidence,
                    validity_start=excluded.validity_start,
                    validity_end=excluded.validity_end,
                    metadata_json=excluded.metadata_json
                """,
                (
                    asset.workflow_id,
                    asset.title,
                    asset.workflow_type,
                    json.dumps(asset.trigger_patterns),
                    asset.steps_markdown,
                    json.dumps(asset.steps_json),
                    json.dumps(asset.prerequisites),
                    json.dumps(asset.expected_outputs),
                    asset.confidence,
                    asset.validity_start,
                    asset.validity_end,
                    json.dumps(asset.metadata_json),
                ),
            )
        return asset

    def search(self, query: str, *, limit: int = 10) -> list[WorkflowAsset]:
        tokens = [token for token in query.lower().split() if len(token) > 2]
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM workflow_assets LIMIT 300").fetchall()
        out: list[tuple[float, WorkflowAsset]] = []
        for row in rows:
            hay = " ".join(
                [
                    str(row["title"] or ""),
                    str(row["workflow_type"] or ""),
                    str(row["steps_markdown"] or ""),
                    " ".join(json.loads(row["trigger_patterns_json"] or "[]")),
                ]
            ).lower()
            score = sum(1 for token in tokens if token in hay)
            if tokens and score == 0:
                continue
            out.append(
                (
                    float(score or 1),
                    WorkflowAsset(
                        workflow_id=str(row["workflow_id"]),
                        title=str(row["title"]),
                        workflow_type=row["workflow_type"],
                        trigger_patterns=[
                            str(v) for v in json.loads(row["trigger_patterns_json"] or "[]")
                        ],
                        steps_markdown=row["steps_markdown"],
                        steps_json=json.loads(row["steps_json"] or "[]"),
                        prerequisites=[
                            str(v) for v in json.loads(row["prerequisites_json"] or "[]")
                        ],
                        expected_outputs=[
                            str(v) for v in json.loads(row["expected_outputs_json"] or "[]")
                        ],
                        confidence=float(row["confidence"] or 0.0),
                        validity_start=row["validity_start"],
                        validity_end=row["validity_end"],
                        metadata_json=json.loads(row["metadata_json"] or "{}"),
                    ),
                )
            )
        out.sort(key=lambda item: (-item[0], -item[1].confidence))
        return [asset for _, asset in out[:limit]]

    def get(self, workflow_id: str) -> WorkflowAsset | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM workflow_assets WHERE workflow_id = ? LIMIT 1", (workflow_id,)
            ).fetchone()
        if row is None:
            return None
        return WorkflowAsset(
            workflow_id=str(row["workflow_id"]),
            title=str(row["title"]),
            workflow_type=row["workflow_type"],
            trigger_patterns=[str(v) for v in json.loads(row["trigger_patterns_json"] or "[]")],
            steps_markdown=row["steps_markdown"],
            steps_json=json.loads(row["steps_json"] or "[]"),
            prerequisites=[str(v) for v in json.loads(row["prerequisites_json"] or "[]")],
            expected_outputs=[str(v) for v in json.loads(row["expected_outputs_json"] or "[]")],
            confidence=float(row["confidence"] or 0.0),
            validity_start=row["validity_start"],
            validity_end=row["validity_end"],
            metadata_json=json.loads(row["metadata_json"] or "{}"),
        )


class EvidenceRepository:
    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)

    def add(self, link: EvidenceLink) -> EvidenceLink:
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO evidence_links (
                    evidence_id, target_type, target_id, artifact_id, segment_id,
                    evidence_rank, evidence_role, quote_text, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    link.evidence_id,
                    link.target_type,
                    link.target_id,
                    link.artifact_id,
                    link.segment_id,
                    link.evidence_rank,
                    link.evidence_role,
                    link.quote_text,
                    json.dumps(link.metadata_json),
                ),
            )
        return link

    def list_for_target(self, target_type: str, target_id: str) -> list[EvidenceLink]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT * FROM evidence_links
                WHERE target_type = ? AND target_id = ?
                ORDER BY evidence_rank ASC, evidence_id ASC
                """,
                (target_type, target_id),
            ).fetchall()
        return [
            EvidenceLink(
                evidence_id=str(row["evidence_id"]),
                target_type=str(row["target_type"]),
                target_id=str(row["target_id"]),
                artifact_id=row["artifact_id"],
                segment_id=row["segment_id"],
                evidence_rank=int(row["evidence_rank"] or 0),
                evidence_role=str(row["evidence_role"] or "support"),
                quote_text=row["quote_text"],
                metadata_json=json.loads(row["metadata_json"] or "{}"),
            )
            for row in rows
        ]


__all__ = ["EvidenceRepository", "FactRepository", "WorkflowRepository", "_hash_id"]
