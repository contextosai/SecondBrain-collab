"""Typed repositories for people graph identity records."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.db import get_connection


def _hash_id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha1("::".join(parts).encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}"


class PersonRecord(BaseModel):
    person_id: str
    display_name: str
    normalized_name: str
    status: str = "active"
    source_confidence: float = 0.0
    last_seen_at: str | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)


class PersonIdentifierRecord(BaseModel):
    identifier_id: str
    person_id: str
    identifier_type: str
    normalized_value: str
    raw_value: str | None = None
    is_verified: bool = False
    source_kind: str = ""
    source_ref: str | None = None
    confidence: float = 0.0
    valid_from: str | None = None
    valid_to: str | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)


class PersonObservationRecord(BaseModel):
    observation_id: str
    person_id: str | None = None
    observation_type: str
    source_kind: str
    source_ref: str | None = None
    observed_name: str | None = None
    observed_value: str | None = None
    confidence: float = 0.0
    observed_at: str
    metadata_json: dict[str, Any] = Field(default_factory=dict)


class PersonMergeCandidateRecord(BaseModel):
    candidate_id: str
    candidate_kind: str
    owner_text: str
    normalized_owner: str = ""
    extracted_email: str | None = None
    matched_person_id: str | None = None
    score: float = 0.0
    rationale: str | None = None
    status: str = "open"
    source_kind: str = ""
    source_ref: str | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)


class PersonRelationshipRecord(BaseModel):
    relationship_id: str
    from_person_id: str
    to_entity_id: str
    to_entity_type: str
    relationship_type: str
    confidence: float = 0.0
    first_observed_at: str
    last_observed_at: str
    valid_from: str | None = None
    valid_to: str | None = None
    source_kind: str = ""
    source_ref: str | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)


class PersonRepository:
    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)

    def list_people(self) -> list[dict[str, Any]]:
        if not self._schema_ready():
            return []
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            person_rows = conn.execute(
                """
                SELECT person_id, display_name, normalized_name, status,
                       source_confidence, last_seen_at, metadata_json
                FROM persons
                ORDER BY COALESCE(last_seen_at, '') DESC, display_name ASC
                """
            ).fetchall()
            identifiers = conn.execute(
                """
                SELECT person_id, identifier_type, normalized_value, raw_value
                FROM person_identifiers
                ORDER BY person_id ASC, identifier_type ASC, normalized_value ASC
                """
            ).fetchall()

        identifiers_by_person: dict[str, list[sqlite3.Row]] = {}
        for row in identifiers:
            identifiers_by_person.setdefault(str(row["person_id"]), []).append(row)

        people: list[dict[str, Any]] = []
        for row in person_rows:
            metadata = self._json_load(row["metadata_json"])
            aliases = list(metadata.get("aliases") or [])
            phones = [
                str(identifier["normalized_value"])
                for identifier in identifiers_by_person.get(str(row["person_id"]), [])
                if str(identifier["identifier_type"]) == "phone"
            ]
            emails = [
                str(identifier["normalized_value"])
                for identifier in identifiers_by_person.get(str(row["person_id"]), [])
                if str(identifier["identifier_type"]) == "email"
            ]
            accounts = {
                str(identifier["identifier_type"]).split(":", 1)[1]: str(
                    identifier["normalized_value"]
                )
                for identifier in identifiers_by_person.get(str(row["person_id"]), [])
                if str(identifier["identifier_type"]).startswith("account:")
                and ":" in str(identifier["identifier_type"])
            }
            people.append(
                {
                    "node_id": str(row["person_id"]),
                    "node_type": "Person",
                    "display_name": str(row["display_name"]),
                    "normalized_name": str(row["normalized_name"]),
                    "emails": emails,
                    "emails_lower": {email.lower() for email in emails},
                    "phones": phones,
                    "accounts": accounts,
                    "aliases": aliases,
                    "team": str(metadata.get("team") or ""),
                    "timezone": str(metadata.get("timezone") or ""),
                    "preferences": dict(metadata.get("preferences") or {}),
                    "last_seen_at": row["last_seen_at"],
                    "source_confidence": float(row["source_confidence"] or 0.0),
                    "metadata": metadata,
                    "source_path": metadata.get("source_ref"),
                }
            )
        return people

    def get_person(self, person_id: str) -> dict[str, Any] | None:
        if not self._schema_ready():
            return None
        for person in self.list_people():
            if person["node_id"] == person_id:
                return person
        return None

    def upsert_person(self, record: PersonRecord) -> PersonRecord:
        if not self._schema_ready():
            return record
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO persons (
                    person_id, display_name, normalized_name, status,
                    source_confidence, last_seen_at, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(person_id) DO UPDATE SET
                    display_name=excluded.display_name,
                    normalized_name=excluded.normalized_name,
                    status=excluded.status,
                    source_confidence=excluded.source_confidence,
                    last_seen_at=excluded.last_seen_at,
                    metadata_json=excluded.metadata_json,
                    updated_at=datetime('now')
                """,
                (
                    record.person_id,
                    record.display_name,
                    record.normalized_name,
                    record.status,
                    record.source_confidence,
                    record.last_seen_at,
                    json.dumps(record.metadata_json, ensure_ascii=True),
                ),
            )
        return record

    def upsert_identifier(self, record: PersonIdentifierRecord) -> PersonIdentifierRecord:
        if not self._schema_ready():
            return record
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO person_identifiers (
                    identifier_id, person_id, identifier_type, normalized_value, raw_value,
                    is_verified, source_kind, source_ref, confidence, valid_from, valid_to,
                    metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(person_id, identifier_type, normalized_value) DO UPDATE SET
                    raw_value=excluded.raw_value,
                    is_verified=MAX(person_identifiers.is_verified, excluded.is_verified),
                    source_kind=excluded.source_kind,
                    source_ref=excluded.source_ref,
                    confidence=MAX(person_identifiers.confidence, excluded.confidence),
                    valid_from=COALESCE(person_identifiers.valid_from, excluded.valid_from),
                    valid_to=excluded.valid_to,
                    metadata_json=excluded.metadata_json,
                    updated_at=datetime('now')
                """,
                (
                    record.identifier_id,
                    record.person_id,
                    record.identifier_type,
                    record.normalized_value,
                    record.raw_value,
                    1 if record.is_verified else 0,
                    record.source_kind,
                    record.source_ref,
                    record.confidence,
                    record.valid_from,
                    record.valid_to,
                    json.dumps(record.metadata_json, ensure_ascii=True),
                ),
            )
        return record

    def add_observation(self, record: PersonObservationRecord) -> PersonObservationRecord:
        if not self._schema_ready():
            return record
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO person_observations (
                    observation_id, person_id, observation_type, source_kind, source_ref,
                    observed_name, observed_value, confidence, observed_at, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.observation_id,
                    record.person_id,
                    record.observation_type,
                    record.source_kind,
                    record.source_ref,
                    record.observed_name,
                    record.observed_value,
                    record.confidence,
                    record.observed_at,
                    json.dumps(record.metadata_json, ensure_ascii=True),
                ),
            )
        return record

    def upsert_merge_candidate(
        self, record: PersonMergeCandidateRecord
    ) -> PersonMergeCandidateRecord:
        if not self._schema_ready():
            return record
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO person_merge_candidates (
                    candidate_id, candidate_kind, owner_text, normalized_owner,
                    extracted_email, matched_person_id, score, rationale, status,
                    source_kind, source_ref, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(candidate_id) DO UPDATE SET
                    candidate_kind=excluded.candidate_kind,
                    owner_text=excluded.owner_text,
                    normalized_owner=excluded.normalized_owner,
                    extracted_email=excluded.extracted_email,
                    matched_person_id=excluded.matched_person_id,
                    score=excluded.score,
                    rationale=excluded.rationale,
                    status=excluded.status,
                    source_kind=excluded.source_kind,
                    source_ref=excluded.source_ref,
                    metadata_json=excluded.metadata_json,
                    updated_at=datetime('now')
                """,
                (
                    record.candidate_id,
                    record.candidate_kind,
                    record.owner_text,
                    record.normalized_owner,
                    record.extracted_email,
                    record.matched_person_id,
                    record.score,
                    record.rationale,
                    record.status,
                    record.source_kind,
                    record.source_ref,
                    json.dumps(record.metadata_json, ensure_ascii=True),
                ),
            )
        return record

    def list_merge_candidates(
        self,
        *,
        status: str | None = None,
        candidate_kind: str | None = None,
        source_kind: str | None = None,
    ) -> list[PersonMergeCandidateRecord]:
        if not self._schema_ready():
            return []
        where_clauses: list[str] = []
        params: list[Any] = []
        if status:
            where_clauses.append("status = ?")
            params.append(status)
        if candidate_kind:
            where_clauses.append("candidate_kind = ?")
            params.append(candidate_kind)
        if source_kind:
            where_clauses.append("source_kind = ?")
            params.append(source_kind)
        where = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT * FROM person_merge_candidates
                {where}
                ORDER BY updated_at DESC, candidate_id ASC
                """,
                tuple(params),
            ).fetchall()
        return [
            PersonMergeCandidateRecord(
                candidate_id=str(row["candidate_id"]),
                candidate_kind=str(row["candidate_kind"]),
                owner_text=str(row["owner_text"]),
                normalized_owner=str(row["normalized_owner"] or ""),
                extracted_email=row["extracted_email"],
                matched_person_id=row["matched_person_id"],
                score=float(row["score"] or 0.0),
                rationale=row["rationale"],
                status=str(row["status"] or "open"),
                source_kind=str(row["source_kind"] or ""),
                source_ref=row["source_ref"],
                metadata_json=self._json_load(row["metadata_json"]),
            )
            for row in rows
        ]

    def get_merge_candidate(self, candidate_id: str) -> PersonMergeCandidateRecord | None:
        if not self._schema_ready():
            return None
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT * FROM person_merge_candidates
                WHERE candidate_id = ?
                LIMIT 1
                """,
                (candidate_id,),
            ).fetchone()
        if row is None:
            return None
        return PersonMergeCandidateRecord(
            candidate_id=str(row["candidate_id"]),
            candidate_kind=str(row["candidate_kind"]),
            owner_text=str(row["owner_text"]),
            normalized_owner=str(row["normalized_owner"] or ""),
            extracted_email=row["extracted_email"],
            matched_person_id=row["matched_person_id"],
            score=float(row["score"] or 0.0),
            rationale=row["rationale"],
            status=str(row["status"] or "open"),
            source_kind=str(row["source_kind"] or ""),
            source_ref=row["source_ref"],
            metadata_json=self._json_load(row["metadata_json"]),
        )

    def find_review_candidate(
        self,
        *,
        candidate_kind: str,
        normalized_owner: str,
        extracted_email: str | None,
        owner_text: str,
        statuses: tuple[str, ...],
    ) -> PersonMergeCandidateRecord | None:
        if not self._schema_ready() or not statuses:
            return None
        placeholders = ", ".join("?" for _ in statuses)
        params: list[Any] = [candidate_kind, *statuses]
        where_clauses = []
        if extracted_email:
            where_clauses.append("extracted_email = ?")
            params.append(extracted_email)
        if normalized_owner:
            where_clauses.append("normalized_owner = ?")
            params.append(normalized_owner)
        where_clauses.append("LOWER(owner_text) = LOWER(?)")
        params.append(owner_text)

        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                f"""
                SELECT * FROM person_merge_candidates
                WHERE candidate_kind = ?
                  AND status IN ({placeholders})
                  AND ({" OR ".join(where_clauses)})
                ORDER BY updated_at DESC, candidate_id ASC
                LIMIT 1
                """,
                tuple(params),
            ).fetchone()
        if row is None:
            return None
        return PersonMergeCandidateRecord(
            candidate_id=str(row["candidate_id"]),
            candidate_kind=str(row["candidate_kind"]),
            owner_text=str(row["owner_text"]),
            normalized_owner=str(row["normalized_owner"] or ""),
            extracted_email=row["extracted_email"],
            matched_person_id=row["matched_person_id"],
            score=float(row["score"] or 0.0),
            rationale=row["rationale"],
            status=str(row["status"] or "open"),
            source_kind=str(row["source_kind"] or ""),
            source_ref=row["source_ref"],
            metadata_json=self._json_load(row["metadata_json"]),
        )

    def decide_merge_candidate(
        self,
        candidate_id: str,
        *,
        status: str,
        matched_person_id: str | None = None,
        decision_notes: str | None = None,
        decided_by: str | None = None,
        decided_at: str | None = None,
    ) -> PersonMergeCandidateRecord | None:
        existing = self.get_merge_candidate(candidate_id)
        if existing is None:
            return None
        metadata = dict(existing.metadata_json)
        metadata["review"] = {
            "status": status,
            "matched_person_id": matched_person_id,
            "decision_notes": decision_notes or "",
            "decided_by": decided_by or "",
            "decided_at": decided_at or "",
        }
        updated = existing.model_copy(
            update={
                "status": status,
                "matched_person_id": matched_person_id or existing.matched_person_id,
                "metadata_json": metadata,
            }
        )
        return self.upsert_merge_candidate(updated)

    def upsert_relationship(self, record: PersonRelationshipRecord) -> PersonRelationshipRecord:
        if not self._schema_ready():
            return record
        existing = self.get_relationship(
            from_person_id=record.from_person_id,
            to_entity_id=record.to_entity_id,
            to_entity_type=record.to_entity_type,
            relationship_type=record.relationship_type,
        )
        metadata = self._merge_relationship_metadata(
            existing.metadata_json if existing is not None else {},
            record.metadata_json,
            source_kind=record.source_kind,
            source_ref=record.source_ref,
        )
        if existing is not None:
            record = record.model_copy(
                update={
                    "relationship_id": existing.relationship_id,
                    "confidence": max(existing.confidence, record.confidence),
                    "first_observed_at": existing.first_observed_at,
                    "metadata_json": metadata,
                }
            )
        else:
            record = record.model_copy(update={"metadata_json": metadata})

        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO person_relationships (
                    relationship_id, from_person_id, to_entity_id, to_entity_type,
                    relationship_type, confidence, first_observed_at, last_observed_at,
                    valid_from, valid_to, source_kind, source_ref, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(from_person_id, to_entity_id, to_entity_type, relationship_type) DO UPDATE SET
                    confidence=MAX(person_relationships.confidence, excluded.confidence),
                    last_observed_at=excluded.last_observed_at,
                    valid_from=COALESCE(person_relationships.valid_from, excluded.valid_from),
                    valid_to=COALESCE(excluded.valid_to, person_relationships.valid_to),
                    source_kind=excluded.source_kind,
                    source_ref=excluded.source_ref,
                    metadata_json=excluded.metadata_json,
                    updated_at=datetime('now')
                """,  # noqa: E501
                (
                    record.relationship_id,
                    record.from_person_id,
                    record.to_entity_id,
                    record.to_entity_type,
                    record.relationship_type,
                    record.confidence,
                    record.first_observed_at,
                    record.last_observed_at,
                    record.valid_from,
                    record.valid_to,
                    record.source_kind,
                    record.source_ref,
                    json.dumps(record.metadata_json, ensure_ascii=True),
                ),
            )
        return record

    def get_relationship(
        self,
        *,
        from_person_id: str,
        to_entity_id: str,
        to_entity_type: str,
        relationship_type: str,
    ) -> PersonRelationshipRecord | None:
        if not self._schema_ready():
            return None
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT * FROM person_relationships
                WHERE from_person_id = ? AND to_entity_id = ? AND to_entity_type = ?
                  AND relationship_type = ?
                LIMIT 1
                """,
                (from_person_id, to_entity_id, to_entity_type, relationship_type),
            ).fetchone()
        if row is None:
            return None
        return PersonRelationshipRecord(
            relationship_id=str(row["relationship_id"]),
            from_person_id=str(row["from_person_id"]),
            to_entity_id=str(row["to_entity_id"]),
            to_entity_type=str(row["to_entity_type"]),
            relationship_type=str(row["relationship_type"]),
            confidence=float(row["confidence"] or 0.0),
            first_observed_at=str(row["first_observed_at"]),
            last_observed_at=str(row["last_observed_at"]),
            valid_from=row["valid_from"],
            valid_to=row["valid_to"],
            source_kind=str(row["source_kind"] or ""),
            source_ref=row["source_ref"],
            metadata_json=self._json_load(row["metadata_json"]),
        )

    def list_relationships_for_person(
        self,
        person_id: str,
        *,
        relationship_type: str | None = None,
        to_entity_type: str | None = None,
        source_kind: str | None = None,
        limit: int = 100,
    ) -> list[PersonRelationshipRecord]:
        if not self._schema_ready():
            return []
        where_clauses = ["from_person_id = ?"]
        params: list[Any] = [person_id]
        if relationship_type:
            where_clauses.append("relationship_type = ?")
            params.append(relationship_type)
        if to_entity_type:
            where_clauses.append("to_entity_type = ?")
            params.append(to_entity_type)
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT * FROM person_relationships
                WHERE {" AND ".join(where_clauses)}
                ORDER BY last_observed_at DESC, relationship_id ASC
                """,
                tuple(params),
            ).fetchall()
        records = [
            PersonRelationshipRecord(
                relationship_id=str(row["relationship_id"]),
                from_person_id=str(row["from_person_id"]),
                to_entity_id=str(row["to_entity_id"]),
                to_entity_type=str(row["to_entity_type"]),
                relationship_type=str(row["relationship_type"]),
                confidence=float(row["confidence"] or 0.0),
                first_observed_at=str(row["first_observed_at"]),
                last_observed_at=str(row["last_observed_at"]),
                valid_from=row["valid_from"],
                valid_to=row["valid_to"],
                source_kind=str(row["source_kind"] or ""),
                source_ref=row["source_ref"],
                metadata_json=self._json_load(row["metadata_json"]),
            )
            for row in rows
        ]
        if source_kind:
            records = [
                row
                for row in records
                if row.source_kind == source_kind
                or source_kind in (row.metadata_json.get("source_kinds") or [])
            ]
        return records[: max(1, int(limit))]

    @classmethod
    def _merge_relationship_metadata(
        cls,
        existing: dict[str, Any],
        incoming: dict[str, Any],
        *,
        source_kind: str,
        source_ref: str | None,
    ) -> dict[str, Any]:
        merged = dict(existing)
        for key, value in incoming.items():
            if key in {"provenance", "roles", "role", "source_kinds", "source_refs"}:
                continue
            merged[key] = value
        merged["support_count"] = int(existing.get("support_count") or 0) + 1
        provenance = cls._merge_json_rows(
            existing.get("provenance") or [],
            incoming.get("provenance") or [],
        )
        if provenance:
            merged["provenance"] = provenance
        source_kinds = cls._merge_str_values(
            existing.get("source_kinds") or [],
            source_kind,
        )
        if source_kinds:
            merged["source_kinds"] = source_kinds
        source_refs = cls._merge_str_values(
            existing.get("source_refs") or [],
            source_ref,
        )
        if source_refs:
            merged["source_refs"] = source_refs
        roles = cls._merge_str_values(
            existing.get("roles") or [],
            existing.get("role"),
            incoming.get("role"),
        )
        if roles:
            merged["roles"] = roles
        if "role" in incoming:
            merged["role"] = incoming.get("role")
        return merged

    @staticmethod
    def _merge_str_values(*groups: Any, limit: int = 25) -> list[str]:
        seen: set[str] = set()
        rows: list[str] = []
        for group in groups:
            values = group if isinstance(group, (list, tuple)) else [group]
            for value in values:
                cleaned = str(value or "").strip()
                if not cleaned or cleaned in seen:
                    continue
                seen.add(cleaned)
                rows.append(cleaned)
        return rows[-limit:]

    @staticmethod
    def _merge_json_rows(*groups: Any, limit: int = 25) -> list[dict[str, Any]]:
        seen: set[str] = set()
        rows: list[dict[str, Any]] = []
        for group in groups:
            values = group if isinstance(group, list) else [group]
            for value in values:
                if not isinstance(value, dict):
                    continue
                key = json.dumps(value, ensure_ascii=True, sort_keys=True)
                if key in seen:
                    continue
                seen.add(key)
                rows.append(dict(value))
        return rows[-limit:]

    def list_observations_for_person(
        self,
        person_id: str,
        *,
        observation_type: str | None = None,
        source_kind: str | None = None,
        limit: int = 100,
    ) -> list[PersonObservationRecord]:
        if not self._schema_ready():
            return []
        where_clauses = ["person_id = ?"]
        params: list[Any] = [person_id]
        if observation_type:
            where_clauses.append("observation_type = ?")
            params.append(observation_type)
        if source_kind:
            where_clauses.append("source_kind = ?")
            params.append(source_kind)
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT * FROM person_observations
                WHERE {" AND ".join(where_clauses)}
                ORDER BY observed_at DESC, observation_id ASC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [
            PersonObservationRecord(
                observation_id=str(row["observation_id"]),
                person_id=row["person_id"],
                observation_type=str(row["observation_type"]),
                source_kind=str(row["source_kind"]),
                source_ref=row["source_ref"],
                observed_name=row["observed_name"],
                observed_value=row["observed_value"],
                confidence=float(row["confidence"] or 0.0),
                observed_at=str(row["observed_at"]),
                metadata_json=self._json_load(row["metadata_json"]),
            )
            for row in rows
        ]

    def _schema_ready(self) -> bool:
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'persons' LIMIT 1"
            ).fetchone()
        return row is not None

    @staticmethod
    def _json_load(value: Any) -> dict[str, Any]:
        if isinstance(value, dict):
            return dict(value)
        if not value:
            return {}
        try:
            loaded = json.loads(str(value))
        except json.JSONDecodeError:
            return {}
        return dict(loaded) if isinstance(loaded, dict) else {}


def relationship_strength_rows(
    db_path: Path,
    *,
    owner_person_id: str,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Return top collaborators for *owner_person_id*, scored by interaction count × recency decay.

    Uses co-occurrence in ``person_observations`` (same ``source_ref``) as a
    proxy for shared interactions (meetings, mail threads, etc.).

    Strength formula: ``count * exp(-days_since_last / 60)``
    — a collaborator seen 10 times 30 days ago scores the same as one seen 20
    times 60 days ago, ensuring recency matters as much as frequency.
    """
    import math
    from datetime import datetime, timezone

    resolved = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
    try:
        with get_connection(resolved) as conn:
            conn.row_factory = sqlite3.Row
            # Guard: table may not exist in all DB versions
            tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='person_observations' LIMIT 1"  # noqa: E501
            ).fetchone()
            if tbl is None:
                return []
            rows = conn.execute(
                """SELECT po2.person_id,
                          COUNT(*) AS interaction_count,
                          MAX(po2.observed_at) AS last_seen
                   FROM person_observations po1
                   JOIN person_observations po2
                     ON po1.source_ref = po2.source_ref
                    AND po2.person_id != po1.person_id
                   WHERE po1.person_id = ?
                   GROUP BY po2.person_id
                   ORDER BY interaction_count DESC
                   LIMIT ?""",
                (owner_person_id, limit),
            ).fetchall()
    except Exception:
        return []

    now = datetime.now(timezone.utc)
    result: list[dict[str, Any]] = []
    for row in rows:
        last_seen = str(row["last_seen"] or "")
        try:
            ts = datetime.fromisoformat(last_seen.replace("Z", "+00:00"))
            days_ago = max(0, (now - ts).days)
        except Exception:
            days_ago = 0
        count = int(row["interaction_count"] or 0)
        strength = count * math.exp(-days_ago / 60.0)
        result.append(
            {
                "person_id": row["person_id"],
                "interaction_count": count,
                "last_seen": last_seen,
                "days_ago": days_ago,
                "relationship_strength": round(strength, 3),
            }
        )
    return result


__all__ = [
    "PersonIdentifierRecord",
    "PersonMergeCandidateRecord",
    "PersonObservationRecord",
    "PersonRelationshipRecord",
    "PersonRecord",
    "PersonRepository",
    "_hash_id",
    "relationship_strength_rows",
]
