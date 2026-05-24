"""Standalone SQLite datastore for Company Brain records.

This module intentionally avoids the shared SecondBrain state DB topology.
Callers provide the SQLite file path, and this store owns only the schema in
that file.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from brain.contracts.envelopes import now_iso
from brain.memory.scoring import adaptive_lexical_score
from brain.memory.store import _build_fts_match_query

from .models import (
    CompanyBrainDataStoreStatus,
    CompanyBrainEvidenceReceipt,
    CompanyBrainKnowledgeAtom,
    CompanyBrainProcedureSkill,
    CompanyBrainProcedureSkillRun,
    CompanyBrainProcedureSkillRunStep,
    CompanyBrainReport,
    CompanyBrainRun,
    CompanyBrainSourceDocument,
    CompanyBrainWorkspace,
)

COMPANY_BRAIN_DATASTORE_FILENAME = "company_brain.db"
COMPANY_BRAIN_DATASTORE_SCHEMA_VERSION = 4

_MAX_LIST_LIMIT = 1000
_T = TypeVar("_T")


@dataclass(frozen=True)
class CompanyBrainKnowledgeAtomFTSHit:
    """One FTS-ranked Company Brain atom from the standalone datastore."""

    atom: CompanyBrainKnowledgeAtom
    score: float
    match_type: str = "fts"


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workspace (
    workspace_id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    root_path TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_document (
    document_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL DEFAULT '',
    source_path TEXT NOT NULL DEFAULT '',
    source_uri TEXT NOT NULL DEFAULT '',
    source_type TEXT NOT NULL DEFAULT 'local_file',
    title TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL DEFAULT '',
    document_type TEXT NOT NULL DEFAULT 'markdown',
    version TEXT,
    source_updated_at TEXT,
    ingested_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_source_document_workspace
    ON source_document (workspace_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_source_document_hash
    ON source_document (content_hash);

CREATE TABLE IF NOT EXISTS evidence_receipt (
    receipt_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL DEFAULT '',
    document_id TEXT NOT NULL DEFAULT '',
    evidence_hash TEXT NOT NULL DEFAULT '',
    source_uri TEXT NOT NULL DEFAULT '',
    source_path TEXT NOT NULL DEFAULT '',
    line_start INTEGER,
    line_end INTEGER,
    anchor TEXT,
    excerpt TEXT NOT NULL DEFAULT '',
    text_span TEXT,
    chunk_hash TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 1.0,
    retrieved_at TEXT NOT NULL,
    permissions_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_evidence_receipt_workspace
    ON evidence_receipt (workspace_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_evidence_receipt_document
    ON evidence_receipt (document_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_evidence_receipt_hash
    ON evidence_receipt (evidence_hash);

CREATE TABLE IF NOT EXISTS knowledge_atom (
    atom_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL DEFAULT '',
    run_id TEXT,
    kind TEXT NOT NULL DEFAULT 'fact',
    atom_type TEXT NOT NULL DEFAULT 'fact',
    title TEXT NOT NULL DEFAULT '',
    statement TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    confidence REAL,
    confidence_score REAL NOT NULL DEFAULT 1.0,
    freshness_score REAL NOT NULL DEFAULT 1.0,
    sensitivity_level TEXT NOT NULL DEFAULT 'internal',
    source_document_id TEXT,
    receipt_ids_json TEXT NOT NULL DEFAULT '[]',
    evidence_receipt_ids_json TEXT NOT NULL DEFAULT '[]',
    tags_json TEXT NOT NULL DEFAULT '[]',
    entities_json TEXT NOT NULL DEFAULT '[]',
    valid_from TEXT,
    valid_until TEXT,
    supersedes_json TEXT NOT NULL DEFAULT '[]',
    superseded_by_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_knowledge_atom_workspace
    ON knowledge_atom (workspace_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_knowledge_atom_run
    ON knowledge_atom (run_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_knowledge_atom_kind
    ON knowledge_atom (kind);

CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_atom_fts USING fts5(
    title,
    statement,
    content,
    atom_id UNINDEXED,
    workspace_id UNINDEXED,
    kind UNINDEXED
);

CREATE TRIGGER IF NOT EXISTS knowledge_atom_fts_insert
AFTER INSERT ON knowledge_atom BEGIN
    INSERT INTO knowledge_atom_fts(title, statement, content, atom_id, workspace_id, kind)
    VALUES (new.title, new.statement, new.content, new.atom_id, new.workspace_id, new.kind);
END;

CREATE TRIGGER IF NOT EXISTS knowledge_atom_fts_update
AFTER UPDATE OF title, statement, content, workspace_id, kind ON knowledge_atom BEGIN
    DELETE FROM knowledge_atom_fts WHERE atom_id = old.atom_id;
    INSERT INTO knowledge_atom_fts(title, statement, content, atom_id, workspace_id, kind)
    VALUES (new.title, new.statement, new.content, new.atom_id, new.workspace_id, new.kind);
END;

CREATE TRIGGER IF NOT EXISTS knowledge_atom_fts_delete
AFTER DELETE ON knowledge_atom BEGIN
    DELETE FROM knowledge_atom_fts WHERE atom_id = old.atom_id;
END;

CREATE TABLE IF NOT EXISTS procedure_skill (
    skill_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL DEFAULT '',
    run_id TEXT,
    title TEXT NOT NULL DEFAULT '',
    trigger TEXT NOT NULL DEFAULT '',
    instructions_json TEXT NOT NULL DEFAULT '[]',
    source_entry_ids_json TEXT NOT NULL DEFAULT '[]',
    tags_json TEXT NOT NULL DEFAULT '[]',
    safety_notes_json TEXT NOT NULL DEFAULT '[]',
    evidence_receipt_ids_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_procedure_skill_workspace
    ON procedure_skill (workspace_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_procedure_skill_run
    ON procedure_skill (run_id, updated_at);

CREATE TABLE IF NOT EXISTS procedure_skill_run (
    run_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL DEFAULT '',
    skill_id TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'dry_run',
    status TEXT NOT NULL DEFAULT 'pending',
    step_count INTEGER NOT NULL DEFAULT 0,
    approval_required INTEGER NOT NULL DEFAULT 0,
    inputs_json TEXT NOT NULL DEFAULT '{}',
    steps_json TEXT NOT NULL DEFAULT '[]',
    evidence_receipt_ids_json TEXT NOT NULL DEFAULT '[]',
    policy_controls_json TEXT NOT NULL DEFAULT '{}',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_procedure_skill_run_workspace
    ON procedure_skill_run (workspace_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_procedure_skill_run_skill
    ON procedure_skill_run (skill_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_procedure_skill_run_status
    ON procedure_skill_run (status);

CREATE TABLE IF NOT EXISTS company_brain_run (
    run_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL DEFAULT '',
    run_type TEXT NOT NULL DEFAULT 'compile',
    status TEXT NOT NULL DEFAULT 'pending',
    source_root TEXT NOT NULL DEFAULT '',
    source_count INTEGER NOT NULL DEFAULT 0,
    entry_counts_json TEXT NOT NULL DEFAULT '{}',
    skill_count INTEGER NOT NULL DEFAULT 0,
    atom_count INTEGER NOT NULL DEFAULT 0,
    input_hash TEXT NOT NULL DEFAULT '',
    report_hash TEXT NOT NULL DEFAULT '',
    summary_json TEXT NOT NULL DEFAULT '{}',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    started_at TEXT,
    completed_at TEXT,
    finished_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_company_brain_run_workspace
    ON company_brain_run (workspace_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_company_brain_run_status
    ON company_brain_run (status);
"""


def company_brain_datastore_path(root: Path | str) -> Path:
    """Return the default standalone Company Brain DB path under ``root``."""
    return Path(root).expanduser() / COMPANY_BRAIN_DATASTORE_FILENAME


default_company_brain_db_path = company_brain_datastore_path


class CompanyBrainDataStore:
    """SQLite CRUD surface for the isolated Company Brain datastore."""

    def __init__(self, db_path: Path | str, *, initialize: bool = True) -> None:
        self._db_path = Path(db_path).expanduser()
        if self._db_path != Path(":memory:"):
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
        if initialize:
            self.init_schema()

    @property
    def db_path(self) -> Path:
        """SQLite file backing this store."""
        return self._db_path

    def init_schema(self) -> None:
        """Create the Company Brain schema in this store's own SQLite file."""
        with self._connect() as conn:
            conn.executescript(_SCHEMA_SQL)
            conn.execute(
                """
                INSERT INTO schema_metadata (key, value)
                VALUES ('schema_version', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (str(COMPANY_BRAIN_DATASTORE_SCHEMA_VERSION),),
            )
            conn.execute(
                """
                INSERT INTO knowledge_atom_fts(title, statement, content, atom_id, workspace_id, kind)
                SELECT k.title, k.statement, k.content, k.atom_id, k.workspace_id, k.kind
                FROM knowledge_atom AS k
                WHERE NOT EXISTS (
                    SELECT 1
                    FROM knowledge_atom_fts AS f
                    WHERE f.atom_id = k.atom_id
                )
                """
            )
            conn.commit()

    ensure_schema = init_schema
    initialize = init_schema

    def status(self) -> CompanyBrainDataStoreStatus:
        """Return schema and object counts without implicitly creating the DB."""
        if not self._db_path.exists():
            return CompanyBrainDataStoreStatus(db_path=str(self._db_path), initialized=False)
        with self._connect() as conn:
            version = _schema_version(conn)
            return CompanyBrainDataStoreStatus(
                db_path=str(self._db_path),
                initialized=version >= COMPANY_BRAIN_DATASTORE_SCHEMA_VERSION,
                schema_version=version,
                workspace_count=_table_count(conn, "workspace"),
                source_document_count=_table_count(conn, "source_document"),
                evidence_receipt_count=_table_count(conn, "evidence_receipt"),
                knowledge_atom_count=_table_count(conn, "knowledge_atom"),
                procedure_skill_count=_table_count(conn, "procedure_skill"),
                procedure_skill_run_count=_table_count(conn, "procedure_skill_run"),
                run_count=_table_count(conn, "company_brain_run"),
            )

    def upsert_workspace(self, record: CompanyBrainWorkspace) -> CompanyBrainWorkspace:
        self._upsert(
            "workspace",
            "workspace_id",
            {
                "workspace_id": record.workspace_id,
                "name": record.name,
                "root_path": record.root_path,
                "description": record.description,
                "metadata_json": _json_dumps(record.metadata),
                "created_at": record.created_at,
                "updated_at": record.updated_at,
            },
        )
        return _expect(self.get_workspace(record.workspace_id), "Company Brain workspace")

    put_workspace = upsert_workspace

    def get_workspace(self, workspace_id: str) -> CompanyBrainWorkspace | None:
        return self._get(
            "workspace",
            "workspace_id",
            workspace_id,
            _row_to_workspace,
        )

    def list_workspaces(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> list[CompanyBrainWorkspace]:
        return self._list(
            "workspace",
            _row_to_workspace,
            order_by="updated_at DESC, workspace_id ASC",
            limit=limit,
            offset=offset,
        )

    def upsert_workspace_by_name(
        self,
        name: str,
        *,
        workspace_id: str | None = None,
        root_path: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> CompanyBrainWorkspace:
        """Create or update a workspace from simple fields."""
        now = now_iso()
        return self.upsert_workspace(
            CompanyBrainWorkspace(
                workspace_id=workspace_id or _stable_id("workspace", name.strip() or "company"),
                name=name.strip() or "company",
                root_path=root_path,
                metadata=metadata or {},
                created_at=now,
                updated_at=now,
            )
        )

    def delete_workspace(self, workspace_id: str) -> bool:
        return self._delete("workspace", "workspace_id", workspace_id)

    def upsert_source_document(
        self,
        record: CompanyBrainSourceDocument,
    ) -> CompanyBrainSourceDocument:
        self._upsert(
            "source_document",
            "document_id",
            {
                "document_id": record.document_id,
                "workspace_id": record.workspace_id,
                "source_path": record.source_path or record.source_uri,
                "source_uri": record.source_uri or record.source_path,
                "source_type": record.source_type,
                "title": record.title,
                "content_hash": record.content_hash,
                "document_type": record.document_type,
                "version": record.version,
                "source_updated_at": record.source_updated_at,
                "ingested_at": record.ingested_at,
                "metadata_json": _json_dumps(record.metadata),
                "created_at": record.created_at,
                "updated_at": record.updated_at,
            },
        )
        return _expect(
            self.get_source_document(record.document_id), "Company Brain source document"
        )

    put_source_document = upsert_source_document

    def get_source_document(self, document_id: str) -> CompanyBrainSourceDocument | None:
        return self._get(
            "source_document",
            "document_id",
            document_id,
            _row_to_source_document,
        )

    def list_source_documents(
        self,
        *,
        workspace_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[CompanyBrainSourceDocument]:
        return self._list(
            "source_document",
            _row_to_source_document,
            filters={"workspace_id": workspace_id},
            order_by="updated_at DESC, document_id ASC",
            limit=limit,
            offset=offset,
        )

    def delete_source_document(self, document_id: str) -> bool:
        return self._delete("source_document", "document_id", document_id)

    def upsert_evidence_receipt(
        self,
        record: CompanyBrainEvidenceReceipt,
    ) -> CompanyBrainEvidenceReceipt:
        self._upsert(
            "evidence_receipt",
            "receipt_id",
            {
                "receipt_id": record.receipt_id,
                "workspace_id": record.workspace_id,
                "document_id": record.document_id,
                "evidence_hash": record.evidence_hash or record.chunk_hash,
                "source_uri": record.source_uri or record.source_path,
                "source_path": record.source_path,
                "line_start": record.line_start,
                "line_end": record.line_end,
                "anchor": record.anchor,
                "excerpt": record.excerpt or record.text_span or "",
                "text_span": record.text_span,
                "chunk_hash": record.chunk_hash or record.evidence_hash,
                "confidence": record.confidence,
                "retrieved_at": record.retrieved_at,
                "permissions_json": _json_dumps(record.permissions),
                "metadata_json": _json_dumps(record.metadata),
                "created_at": record.created_at,
                "updated_at": record.updated_at,
            },
        )
        return _expect(self.get_evidence_receipt(record.receipt_id), "Company Brain evidence")

    put_evidence_receipt = upsert_evidence_receipt

    def get_evidence_receipt(self, receipt_id: str) -> CompanyBrainEvidenceReceipt | None:
        return self._get(
            "evidence_receipt",
            "receipt_id",
            receipt_id,
            _row_to_evidence_receipt,
        )

    def list_evidence_receipts(
        self,
        *,
        workspace_id: str | None = None,
        document_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[CompanyBrainEvidenceReceipt]:
        return self._list(
            "evidence_receipt",
            _row_to_evidence_receipt,
            filters={"workspace_id": workspace_id, "document_id": document_id},
            order_by="updated_at DESC, receipt_id ASC",
            limit=limit,
            offset=offset,
        )

    def delete_evidence_receipt(self, receipt_id: str) -> bool:
        return self._delete("evidence_receipt", "receipt_id", receipt_id)

    def upsert_knowledge_atom(
        self,
        record: CompanyBrainKnowledgeAtom,
    ) -> CompanyBrainKnowledgeAtom:
        receipt_ids = record.receipt_ids or record.evidence_receipt_ids
        evidence_ids = record.evidence_receipt_ids or record.receipt_ids
        self._upsert(
            "knowledge_atom",
            "atom_id",
            {
                "atom_id": record.atom_id,
                "workspace_id": record.workspace_id,
                "run_id": record.run_id,
                "kind": record.kind or record.atom_type,
                "atom_type": record.atom_type or record.kind,
                "title": record.title,
                "statement": record.statement or record.content,
                "content": record.content or record.statement,
                "confidence": record.confidence,
                "confidence_score": record.confidence_score,
                "freshness_score": record.freshness_score,
                "sensitivity_level": record.sensitivity_level,
                "source_document_id": record.source_document_id,
                "receipt_ids_json": _json_dumps(receipt_ids),
                "evidence_receipt_ids_json": _json_dumps(evidence_ids),
                "tags_json": _json_dumps(record.tags),
                "entities_json": _json_dumps(record.entities),
                "valid_from": record.valid_from,
                "valid_until": record.valid_until,
                "supersedes_json": _json_dumps(record.supersedes),
                "superseded_by_json": _json_dumps(record.superseded_by),
                "metadata_json": _json_dumps(record.metadata),
                "created_at": record.created_at,
                "updated_at": record.updated_at,
            },
        )
        return _expect(self.get_knowledge_atom(record.atom_id), "Company Brain knowledge atom")

    put_knowledge_atom = upsert_knowledge_atom

    def get_knowledge_atom(self, atom_id: str) -> CompanyBrainKnowledgeAtom | None:
        return self._get("knowledge_atom", "atom_id", atom_id, _row_to_knowledge_atom)

    def list_knowledge_atoms(
        self,
        *,
        workspace_id: str | None = None,
        run_id: str | None = None,
        kind: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[CompanyBrainKnowledgeAtom]:
        return self._list(
            "knowledge_atom",
            _row_to_knowledge_atom,
            filters={"workspace_id": workspace_id, "run_id": run_id, "kind": kind},
            order_by="updated_at DESC, atom_id ASC",
            limit=limit,
            offset=offset,
        )

    def delete_knowledge_atom(self, atom_id: str) -> bool:
        return self._delete("knowledge_atom", "atom_id", atom_id)

    def search_knowledge_atoms_fts(
        self,
        query: str,
        *,
        workspace_id: str | None = None,
        kind: str | None = None,
        limit: int = 50,
    ) -> list[CompanyBrainKnowledgeAtomFTSHit]:
        """Search knowledge atoms with SQLite FTS5, falling back to LIKE."""
        if not query.strip():
            return []
        match_query = _build_fts_match_query(query)
        clauses = ["knowledge_atom_fts MATCH ?"]
        params: list[Any] = [match_query]
        if workspace_id:
            clauses.append("k.workspace_id = ?")
            params.append(workspace_id)
        if kind:
            clauses.append("k.kind = ?")
            params.append(kind)
        where = " AND ".join(clauses)
        params.append(_limit(limit))
        sql = f"""
            SELECT k.*, bm25(knowledge_atom_fts) AS rank
            FROM knowledge_atom_fts
            JOIN knowledge_atom AS k ON k.atom_id = knowledge_atom_fts.atom_id
            WHERE {where}
            ORDER BY rank ASC, k.updated_at DESC, k.atom_id ASC
            LIMIT ?
        """
        try:
            rows = self._fetch_all(sql, tuple(params))
        except sqlite3.OperationalError:
            return self._search_knowledge_atoms_like(
                query,
                workspace_id=workspace_id,
                kind=kind,
                limit=limit,
            )
        return [
            CompanyBrainKnowledgeAtomFTSHit(
                atom=_row_to_knowledge_atom(row),
                score=adaptive_lexical_score(abs(float(row["rank"] or 0.0)), query),
            )
            for row in rows
        ]

    def upsert_procedure_skill(
        self,
        record: CompanyBrainProcedureSkill,
    ) -> CompanyBrainProcedureSkill:
        self._upsert(
            "procedure_skill",
            "skill_id",
            {
                "skill_id": record.skill_id,
                "workspace_id": record.workspace_id,
                "run_id": record.run_id,
                "title": record.title,
                "trigger": record.trigger,
                "instructions_json": _json_dumps(record.instructions),
                "source_entry_ids_json": _json_dumps(record.source_entry_ids),
                "tags_json": _json_dumps(record.tags),
                "safety_notes_json": _json_dumps(record.safety_notes),
                "evidence_receipt_ids_json": _json_dumps(record.evidence_receipt_ids),
                "metadata_json": _json_dumps(record.metadata),
                "created_at": record.created_at,
                "updated_at": record.updated_at,
            },
        )
        return _expect(self.get_procedure_skill(record.skill_id), "Company Brain procedure skill")

    put_procedure_skill = upsert_procedure_skill

    def get_procedure_skill(self, skill_id: str) -> CompanyBrainProcedureSkill | None:
        return self._get("procedure_skill", "skill_id", skill_id, _row_to_procedure_skill)

    def list_procedure_skills(
        self,
        *,
        workspace_id: str | None = None,
        run_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[CompanyBrainProcedureSkill]:
        return self._list(
            "procedure_skill",
            _row_to_procedure_skill,
            filters={"workspace_id": workspace_id, "run_id": run_id},
            order_by="updated_at DESC, skill_id ASC",
            limit=limit,
            offset=offset,
        )

    def delete_procedure_skill(self, skill_id: str) -> bool:
        return self._delete("procedure_skill", "skill_id", skill_id)

    def upsert_procedure_skill_run(
        self,
        record: CompanyBrainProcedureSkillRun,
    ) -> CompanyBrainProcedureSkillRun:
        self._upsert(
            "procedure_skill_run",
            "run_id",
            {
                "run_id": record.run_id,
                "workspace_id": record.workspace_id,
                "skill_id": record.skill_id,
                "mode": record.mode,
                "status": record.status,
                "step_count": int(record.step_count),
                "approval_required": int(record.approval_required),
                "inputs_json": _json_dumps(record.inputs),
                "steps_json": _json_dumps([step.model_dump(mode="json") for step in record.steps]),
                "evidence_receipt_ids_json": _json_dumps(record.evidence_receipt_ids),
                "policy_controls_json": _json_dumps(record.policy_controls),
                "metadata_json": _json_dumps(record.metadata),
                "created_at": record.created_at,
                "updated_at": record.updated_at,
                "completed_at": record.completed_at,
            },
        )
        return _expect(
            self.get_procedure_skill_run(record.run_id), "Company Brain procedure skill run"
        )

    put_procedure_skill_run = upsert_procedure_skill_run

    def get_procedure_skill_run(self, run_id: str) -> CompanyBrainProcedureSkillRun | None:
        return self._get(
            "procedure_skill_run",
            "run_id",
            run_id,
            _row_to_procedure_skill_run,
        )

    def list_procedure_skill_runs(
        self,
        *,
        workspace_id: str | None = None,
        skill_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[CompanyBrainProcedureSkillRun]:
        return self._list(
            "procedure_skill_run",
            _row_to_procedure_skill_run,
            filters={"workspace_id": workspace_id, "skill_id": skill_id, "status": status},
            order_by="updated_at DESC, run_id ASC",
            limit=limit,
            offset=offset,
        )

    def delete_procedure_skill_run(self, run_id: str) -> bool:
        return self._delete("procedure_skill_run", "run_id", run_id)

    def upsert_company_brain_run(self, record: CompanyBrainRun) -> CompanyBrainRun:
        self._upsert(
            "company_brain_run",
            "run_id",
            {
                "run_id": record.run_id,
                "workspace_id": record.workspace_id,
                "run_type": record.run_type,
                "status": record.status,
                "source_root": record.source_root,
                "source_count": int(record.source_count),
                "entry_counts_json": _json_dumps(record.entry_counts),
                "skill_count": int(record.skill_count),
                "atom_count": int(record.atom_count),
                "input_hash": record.input_hash,
                "report_hash": record.report_hash,
                "summary_json": _json_dumps(record.summary),
                "metadata_json": _json_dumps(record.metadata),
                "started_at": record.started_at,
                "completed_at": record.completed_at or record.finished_at,
                "finished_at": record.finished_at or record.completed_at,
                "created_at": record.created_at,
                "updated_at": record.updated_at,
            },
        )
        return _expect(self.get_company_brain_run(record.run_id), "Company Brain run")

    upsert_run = upsert_company_brain_run
    put_company_brain_run = upsert_company_brain_run
    put_run = upsert_company_brain_run

    def get_company_brain_run(self, run_id: str) -> CompanyBrainRun | None:
        return self._get("company_brain_run", "run_id", run_id, _row_to_company_brain_run)

    get_run = get_company_brain_run

    def list_company_brain_runs(
        self,
        *,
        workspace_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[CompanyBrainRun]:
        return self._list(
            "company_brain_run",
            _row_to_company_brain_run,
            filters={"workspace_id": workspace_id, "status": status},
            order_by="updated_at DESC, run_id ASC",
            limit=limit,
            offset=offset,
        )

    list_runs = list_company_brain_runs

    def delete_company_brain_run(self, run_id: str) -> bool:
        return self._delete("company_brain_run", "run_id", run_id)

    delete_run = delete_company_brain_run

    def ingest_report(
        self,
        report: CompanyBrainReport,
        *,
        workspace_id: str | None = None,
    ) -> CompanyBrainRun:
        """Store a deterministic Company Brain compile report as queryable objects."""
        now = now_iso()
        workspace = self.upsert_workspace_by_name(
            report.company,
            workspace_id=workspace_id,
            root_path=report.summary.source_root,
            metadata={"schema_version": report.schema_version},
        )
        run_id = _stable_id("run", workspace.workspace_id, report.generated_at)
        documents_by_source: dict[str, str] = {}
        receipts_by_entry: dict[str, list[str]] = {}

        for entry in report.operating_map:
            document_id = documents_by_source.setdefault(
                entry.source_path,
                _stable_id("source_document", workspace.workspace_id, entry.source_path),
            )
            if self.get_source_document(document_id) is None:
                self.upsert_source_document(
                    CompanyBrainSourceDocument(
                        document_id=document_id,
                        workspace_id=workspace.workspace_id,
                        source_path=entry.source_path,
                        source_uri=entry.source_path,
                        title=Path(entry.source_path).name,
                        content_hash=_file_hash(entry.source_path),
                        document_type=Path(entry.source_path).suffix.lstrip(".") or "markdown",
                        metadata={"compiled_from": report.schema_version},
                        created_at=now,
                        updated_at=now,
                    )
                )
            receipt_ids = self._ingest_entry_receipts(
                entry, workspace.workspace_id, document_id, now
            )
            receipts_by_entry[entry.entry_id] = receipt_ids
            self.upsert_knowledge_atom(
                CompanyBrainKnowledgeAtom(
                    atom_id=entry.entry_id,
                    workspace_id=workspace.workspace_id,
                    run_id=run_id,
                    kind=entry.kind,
                    atom_type=entry.kind,
                    title=entry.title,
                    statement=entry.body or entry.summary,
                    content=entry.body or entry.summary,
                    confidence=1.0,
                    confidence_score=1.0,
                    source_document_id=document_id,
                    receipt_ids=receipt_ids,
                    evidence_receipt_ids=receipt_ids,
                    tags=entry.tags,
                    metadata={
                        "summary": entry.summary,
                        "owner": entry.owner,
                        "signals": entry.signals,
                        "source_path": entry.source_path,
                        "line": entry.line,
                    },
                    created_at=now,
                    updated_at=now,
                )
            )

        for skill in report.skills:
            receipt_ids = _dedupe(
                receipt_id
                for entry_id in skill.source_entry_ids
                for receipt_id in receipts_by_entry.get(entry_id, [])
            )
            self.upsert_procedure_skill(
                CompanyBrainProcedureSkill(
                    skill_id=skill.skill_id,
                    workspace_id=workspace.workspace_id,
                    run_id=run_id,
                    title=skill.title,
                    trigger=skill.trigger,
                    instructions=skill.instructions,
                    source_entry_ids=skill.source_entry_ids,
                    tags=skill.tags,
                    safety_notes=skill.safety_notes,
                    evidence_receipt_ids=receipt_ids,
                    metadata={
                        "schema_version": report.schema_version,
                        "citation_hashes": [citation.chunk_hash for citation in skill.citations],
                    },
                    created_at=now,
                    updated_at=now,
                )
            )

        return self.upsert_company_brain_run(
            CompanyBrainRun(
                run_id=run_id,
                workspace_id=workspace.workspace_id,
                status="completed",
                source_root=report.summary.source_root,
                source_count=report.summary.source_count,
                entry_counts=report.summary.entry_counts,
                skill_count=report.summary.skill_count,
                atom_count=len(report.operating_map),
                input_hash=_stable_id(
                    "input", report.summary.source_root, report.summary.source_count
                ),
                report_hash=_report_hash(report),
                summary=report.summary.model_dump(mode="json"),
                metadata={
                    "schema_version": report.schema_version,
                    "warnings": report.summary.warnings,
                },
                started_at=report.generated_at,
                completed_at=now,
                finished_at=now,
                created_at=now,
                updated_at=now,
            )
        )

    def _ingest_entry_receipts(
        self,
        entry: Any,
        workspace_id: str,
        document_id: str,
        now: str,
    ) -> list[str]:
        receipt_ids: list[str] = []
        for idx, citation in enumerate(entry.citations):
            receipt_id = _stable_id("evidence", workspace_id, entry.entry_id, idx)
            receipt_ids.append(receipt_id)
            self.upsert_evidence_receipt(
                CompanyBrainEvidenceReceipt(
                    receipt_id=receipt_id,
                    workspace_id=workspace_id,
                    document_id=document_id,
                    evidence_hash=citation.chunk_hash,
                    source_uri=citation.source_path,
                    source_path=citation.source_path,
                    line_start=entry.line,
                    line_end=entry.line,
                    anchor=citation.anchor,
                    excerpt=citation.text_span or "",
                    text_span=citation.text_span,
                    chunk_hash=citation.chunk_hash,
                    confidence=citation.score if citation.score is not None else 1.0,
                    retrieved_at=citation.retrieved_at,
                    metadata={"source_entry_id": entry.entry_id},
                    created_at=now,
                    updated_at=now,
                )
            )
        return receipt_ids

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _upsert(self, table: str, key_column: str, values: Mapping[str, Any]) -> None:
        columns = list(values)
        assignments = [
            f"{column} = excluded.{column}" for column in columns if column != key_column
        ]
        with self._connect() as conn:
            conn.execute(
                f"""
                INSERT INTO {table} ({", ".join(columns)})
                VALUES ({", ".join("?" for _ in columns)})
                ON CONFLICT({key_column}) DO UPDATE SET {", ".join(assignments)}
                """,
                tuple(values[column] for column in columns),
            )
            conn.commit()

    def _get(
        self,
        table: str,
        key_column: str,
        value: str,
        row_to_model: Callable[[sqlite3.Row], _T],
    ) -> _T | None:
        row = self._fetch_one(f"SELECT * FROM {table} WHERE {key_column} = ? LIMIT 1", (value,))
        return row_to_model(row) if row is not None else None

    def _list(
        self,
        table: str,
        row_to_model: Callable[[sqlite3.Row], _T],
        *,
        filters: Mapping[str, str | None] | None = None,
        order_by: str,
        limit: int,
        offset: int,
    ) -> list[_T]:
        where, params = _where(filters or {})
        rows = self._fetch_all(
            f"SELECT * FROM {table} {where} ORDER BY {order_by} LIMIT ? OFFSET ?",
            (*params, _limit(limit), _offset(offset)),
        )
        return [row_to_model(row) for row in rows]

    def _fetch_one(self, query: str, params: tuple[Any, ...]) -> sqlite3.Row | None:
        with self._connect() as conn:
            return conn.execute(query, params).fetchone()

    def _fetch_all(self, query: str, params: tuple[Any, ...]) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return list(conn.execute(query, params).fetchall())

    def _search_knowledge_atoms_like(
        self,
        query: str,
        *,
        workspace_id: str | None,
        kind: str | None,
        limit: int,
    ) -> list[CompanyBrainKnowledgeAtomFTSHit]:
        clauses = ["(title LIKE ? OR statement LIKE ? OR content LIKE ?)"]
        needle = f"%{query.strip()}%"
        params: list[Any] = [needle, needle, needle]
        if workspace_id:
            clauses.append("workspace_id = ?")
            params.append(workspace_id)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        params.append(_limit(limit))
        rows = self._fetch_all(
            f"""
            SELECT *
            FROM knowledge_atom
            WHERE {" AND ".join(clauses)}
            ORDER BY updated_at DESC, atom_id ASC
            LIMIT ?
            """,
            tuple(params),
        )
        fallback_score = max(0.35, adaptive_lexical_score(3.0, query))
        return [
            CompanyBrainKnowledgeAtomFTSHit(
                atom=_row_to_knowledge_atom(row),
                score=fallback_score,
                match_type="fts_fallback",
            )
            for row in rows
        ]

    def _delete(self, table: str, id_column: str, value: str) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(f"DELETE FROM {table} WHERE {id_column} = ?", (value,))
            conn.commit()
        return cursor.rowcount > 0


def _row_to_workspace(row: sqlite3.Row) -> CompanyBrainWorkspace:
    return CompanyBrainWorkspace(
        workspace_id=str(row["workspace_id"]),
        name=str(row["name"] or ""),
        root_path=str(row["root_path"] or ""),
        description=str(row["description"] or ""),
        metadata=_json_dict(row["metadata_json"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_source_document(row: sqlite3.Row) -> CompanyBrainSourceDocument:
    return CompanyBrainSourceDocument(
        document_id=str(row["document_id"]),
        workspace_id=str(row["workspace_id"] or ""),
        source_path=str(row["source_path"] or ""),
        source_uri=str(row["source_uri"] or row["source_path"] or ""),
        source_type=str(row["source_type"] or "local_file"),
        title=str(row["title"] or ""),
        content_hash=str(row["content_hash"] or ""),
        document_type=str(row["document_type"] or "markdown"),
        version=_str_or_none(row["version"]),
        source_updated_at=_str_or_none(row["source_updated_at"]),
        ingested_at=str(row["ingested_at"]),
        metadata=_json_dict(row["metadata_json"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_evidence_receipt(row: sqlite3.Row) -> CompanyBrainEvidenceReceipt:
    return CompanyBrainEvidenceReceipt(
        receipt_id=str(row["receipt_id"]),
        workspace_id=str(row["workspace_id"] or ""),
        document_id=str(row["document_id"] or ""),
        evidence_hash=str(row["evidence_hash"] or ""),
        source_uri=str(row["source_uri"] or row["source_path"] or ""),
        source_path=str(row["source_path"] or ""),
        line_start=_optional_int(row["line_start"]),
        line_end=_optional_int(row["line_end"]),
        anchor=_str_or_none(row["anchor"]),
        excerpt=str(row["excerpt"] or ""),
        text_span=_str_or_none(row["text_span"]),
        chunk_hash=str(row["chunk_hash"] or row["evidence_hash"] or ""),
        confidence=float(row["confidence"] or 0.0),
        retrieved_at=str(row["retrieved_at"]),
        permissions=[str(item) for item in _json_list(row["permissions_json"])],
        metadata=_json_dict(row["metadata_json"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_knowledge_atom(row: sqlite3.Row) -> CompanyBrainKnowledgeAtom:
    receipt_ids = [str(item) for item in _json_list(row["receipt_ids_json"])]
    evidence_ids = [str(item) for item in _json_list(row["evidence_receipt_ids_json"])]
    return CompanyBrainKnowledgeAtom(
        atom_id=str(row["atom_id"]),
        workspace_id=str(row["workspace_id"] or ""),
        run_id=_str_or_none(row["run_id"]),
        kind=str(row["kind"] or "fact"),
        atom_type=str(row["atom_type"] or row["kind"] or "fact"),
        title=str(row["title"] or ""),
        statement=str(row["statement"] or ""),
        content=str(row["content"] or row["statement"] or ""),
        confidence=_optional_float(row["confidence"]),
        confidence_score=float(row["confidence_score"] or 0.0),
        freshness_score=float(row["freshness_score"] or 0.0),
        sensitivity_level=str(row["sensitivity_level"] or "internal"),
        source_document_id=_str_or_none(row["source_document_id"]),
        receipt_ids=receipt_ids,
        evidence_receipt_ids=evidence_ids,
        tags=[str(item) for item in _json_list(row["tags_json"])],
        entities=[str(item) for item in _json_list(row["entities_json"])],
        valid_from=_str_or_none(row["valid_from"]),
        valid_until=_str_or_none(row["valid_until"]),
        supersedes=[str(item) for item in _json_list(row["supersedes_json"])],
        superseded_by=[str(item) for item in _json_list(row["superseded_by_json"])],
        metadata=_json_dict(row["metadata_json"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_procedure_skill(row: sqlite3.Row) -> CompanyBrainProcedureSkill:
    return CompanyBrainProcedureSkill(
        skill_id=str(row["skill_id"]),
        workspace_id=str(row["workspace_id"] or ""),
        run_id=_str_or_none(row["run_id"]),
        title=str(row["title"] or ""),
        trigger=str(row["trigger"] or ""),
        instructions=[str(item) for item in _json_list(row["instructions_json"])],
        source_entry_ids=[str(item) for item in _json_list(row["source_entry_ids_json"])],
        tags=[str(item) for item in _json_list(row["tags_json"])],
        safety_notes=[str(item) for item in _json_list(row["safety_notes_json"])],
        evidence_receipt_ids=[str(item) for item in _json_list(row["evidence_receipt_ids_json"])],
        metadata=_json_dict(row["metadata_json"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_procedure_skill_run(row: sqlite3.Row) -> CompanyBrainProcedureSkillRun:
    return CompanyBrainProcedureSkillRun(
        run_id=str(row["run_id"]),
        skill_id=str(row["skill_id"] or ""),
        workspace_id=str(row["workspace_id"] or ""),
        mode=str(row["mode"] or "dry_run"),
        status=str(row["status"] or "pending"),
        step_count=int(row["step_count"] or 0),
        approval_required=bool(row["approval_required"]),
        inputs=_json_dict(row["inputs_json"]),
        steps=_procedure_skill_run_steps(row["steps_json"]),
        evidence_receipt_ids=[str(item) for item in _json_list(row["evidence_receipt_ids_json"])],
        policy_controls=_json_dict(row["policy_controls_json"]),
        metadata=_json_dict(row["metadata_json"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        completed_at=_str_or_none(row["completed_at"]),
    )


def _row_to_company_brain_run(row: sqlite3.Row) -> CompanyBrainRun:
    return CompanyBrainRun(
        run_id=str(row["run_id"]),
        workspace_id=str(row["workspace_id"] or ""),
        run_type=str(row["run_type"] or "compile"),
        status=str(row["status"] or "pending"),
        source_root=str(row["source_root"] or ""),
        source_count=int(row["source_count"] or 0),
        entry_counts={
            str(key): int(value) for key, value in _json_dict(row["entry_counts_json"]).items()
        },
        skill_count=int(row["skill_count"] or 0),
        atom_count=int(row["atom_count"] or 0),
        input_hash=str(row["input_hash"] or ""),
        report_hash=str(row["report_hash"] or ""),
        summary=_json_dict(row["summary_json"]),
        metadata=_json_dict(row["metadata_json"]),
        started_at=_str_or_none(row["started_at"]),
        completed_at=_str_or_none(row["completed_at"]),
        finished_at=_str_or_none(row["finished_at"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _schema_version(conn: sqlite3.Connection) -> int:
    try:
        row = conn.execute(
            "SELECT value FROM schema_metadata WHERE key = 'schema_version' LIMIT 1"
        ).fetchone()
    except sqlite3.OperationalError:
        row = None
    return int(row["value"] or 0) if row is not None else 0


def _table_count(conn: sqlite3.Connection, table: str) -> int:
    try:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    except sqlite3.OperationalError:
        return 0


def _where(filters: Mapping[str, str | None]) -> tuple[str, tuple[Any, ...]]:
    clauses = [f"{column} = ?" for column, value in filters.items() if value is not None]
    params = tuple(value for value in filters.values() if value is not None)
    return (f"WHERE {' AND '.join(clauses)}", params) if clauses else ("", ())


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def _json_dict(value: Any) -> dict[str, Any]:
    payload = _json_loads(value, {})
    return payload if isinstance(payload, dict) else {}


def _json_list(value: Any) -> list[Any]:
    payload = _json_loads(value, [])
    return payload if isinstance(payload, list) else []


def _procedure_skill_run_steps(value: Any) -> list[CompanyBrainProcedureSkillRunStep]:
    steps: list[CompanyBrainProcedureSkillRunStep] = []
    for idx, item in enumerate(_json_list(value), start=1):
        if isinstance(item, dict):
            steps.append(CompanyBrainProcedureSkillRunStep.model_validate(item))
        elif item:
            steps.append(
                CompanyBrainProcedureSkillRunStep(
                    step_id=f"step-{idx}",
                    title=str(item),
                )
            )
    return steps


def _json_loads(value: Any, default: Any) -> Any:
    if not isinstance(value, str) or not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def _optional_int(value: Any) -> int | None:
    return int(value) if value is not None else None


def _optional_float(value: Any) -> float | None:
    return float(value) if value is not None else None


def _str_or_none(value: Any) -> str | None:
    return str(value) if value is not None else None


def _expect(value: _T | None, label: str) -> _T:
    if value is None:
        raise RuntimeError(f"Failed to persist {label}")
    return value


def _limit(value: int) -> int:
    return max(0, min(int(value), _MAX_LIST_LIMIT))


def _offset(value: int) -> int:
    return max(0, int(value))


def _dedupe(values: Any) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        normalized = str(value)
        if normalized in seen:
            continue
        seen.add(normalized)
        result.append(normalized)
    return result


def _stable_id(*parts: object) -> str:
    raw = "\x1f".join(str(part) for part in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _file_hash(path: str) -> str:
    source = Path(path)
    try:
        return hashlib.sha256(source.read_bytes()).hexdigest()
    except OSError:
        return _stable_id("missing-source", path)


def _report_hash(report: CompanyBrainReport) -> str:
    payload = report.model_dump(mode="json")
    payload.pop("generated_at", None)
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]
