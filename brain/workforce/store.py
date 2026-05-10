"""SQLite persistence for workforce runs, roles, bindings, and lessons."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, domain_migrations_dir, resolve_db_path
from brain.state.db import get_connection
from brain.workforce.models import WorkforceLesson, WorkforceProposal


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=True, sort_keys=True)


def _json_loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


class WorkforceStore:
    """Durable store for workforce runtime state."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = resolve_db_path(db_path, StateDatabase.WORK)
        run_migrations(
            self.db_path,
            migrations_dir=domain_migrations_dir(StateDatabase.WORK),
        )

    def create_run(
        self,
        *,
        workforce_id: str,
        workforce_version: str,
        title: str,
        selected_project_ids: list[str],
        status: str,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        run_id = f"wfrc_{uuid.uuid4().hex[:12]}"
        now = utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO workforce_runs (
                    run_id, workforce_id, workforce_version, status, title,
                    selected_project_ids_json, metadata_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    workforce_id,
                    workforce_version,
                    status,
                    title,
                    _json_dumps(selected_project_ids),
                    _json_dumps(metadata or {}),
                    now,
                    now,
                ),
            )
        return self.get_run(run_id) or {
            "run_id": run_id,
            "workforce_id": workforce_id,
            "status": status,
        }

    def update_run(self, run_id: str, **fields: Any) -> dict[str, Any]:
        allowed = {
            "status",
            "dashboard_uri",
            "error",
            "metadata_json",
        }
        updates: list[str] = []
        params: list[Any] = []
        for key, value in fields.items():
            column = key
            if key == "metadata":
                column = "metadata_json"
                value = _json_dumps(value or {})
            if column not in allowed:
                continue
            updates.append(f"{column} = ?")
            params.append(value)
        if updates:
            updates.append("updated_at = ?")
            params.append(utc_now())
            params.append(run_id)
            with get_connection(self.db_path) as conn:
                conn.execute(
                    f"UPDATE workforce_runs SET {', '.join(updates)} WHERE run_id = ?",
                    tuple(params),
                )
        return self.get_run(run_id) or {"run_id": run_id}

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT run_id, workforce_id, workforce_version, status, title, dashboard_uri,
                       selected_project_ids_json, error, metadata_json, created_at, updated_at
                FROM workforce_runs WHERE run_id = ?
                """,
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        payload = {
            "run_id": row[0],
            "workforce_id": row[1],
            "workforce_version": row[2],
            "status": row[3],
            "title": row[4],
            "dashboard_uri": row[5] or "",
            "selected_project_ids": list(_json_loads(row[6], [])),
            "error": row[7] or "",
            "metadata": dict(_json_loads(row[8], {})),
            "created_at": row[9],
            "updated_at": row[10],
        }
        payload["role_runs"] = self.list_role_runs(run_id=run_id)
        return payload

    def list_runs(
        self, *, workforce_id: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        query = """
            SELECT run_id FROM workforce_runs
        """
        params: list[Any] = []
        if workforce_id:
            query += " WHERE workforce_id = ?"
            params.append(workforce_id)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return [row for item in rows if (row := self.get_run(str(item[0]))) is not None]

    def upsert_project_binding(
        self,
        *,
        workforce_id: str,
        project_id: str,
        status: str = "active",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO workforce_project_bindings (
                    workforce_id, project_id, status, metadata_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(workforce_id, project_id) DO UPDATE SET
                    status=excluded.status,
                    metadata_json=excluded.metadata_json,
                    updated_at=excluded.updated_at
                """,
                (workforce_id, project_id, status, _json_dumps(metadata or {}), now, now),
            )
        return {
            "workforce_id": workforce_id,
            "project_id": project_id,
            "status": status,
            "metadata": metadata or {},
            "updated_at": now,
        }

    def create_role_run(
        self,
        *,
        run_id: str,
        workforce_id: str,
        role_id: str,
        status: str,
        session_id: str | None = None,
        project_id: str | None = None,
        artifact_uri: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        role_run_id = f"wfrr_{uuid.uuid4().hex[:12]}"
        now = utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO workforce_role_runs (
                    role_run_id, run_id, workforce_id, role_id, project_id, session_id,
                    status, artifact_uri, metadata_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    role_run_id,
                    run_id,
                    workforce_id,
                    role_id,
                    project_id,
                    session_id,
                    status,
                    artifact_uri,
                    _json_dumps(metadata or {}),
                    now,
                    now,
                ),
            )
        return {
            "role_run_id": role_run_id,
            "run_id": run_id,
            "workforce_id": workforce_id,
            "role_id": role_id,
            "project_id": project_id,
            "session_id": session_id,
            "status": status,
            "artifact_uri": artifact_uri,
            "metadata": metadata or {},
            "created_at": now,
            "updated_at": now,
        }

    def update_role_run(self, role_run_id: str, **fields: Any) -> dict[str, Any]:
        allowed = {
            "status",
            "session_id",
            "artifact_uri",
            "metadata_json",
        }
        updates: list[str] = []
        params: list[Any] = []
        for key, value in fields.items():
            column = key
            if key == "metadata":
                column = "metadata_json"
                value = _json_dumps(value or {})
            if column not in allowed:
                continue
            updates.append(f"{column} = ?")
            params.append(value)
        if updates:
            updates.append("updated_at = ?")
            params.append(utc_now())
            params.append(role_run_id)
            with get_connection(self.db_path) as conn:
                conn.execute(
                    f"UPDATE workforce_role_runs SET {', '.join(updates)} WHERE role_run_id = ?",
                    tuple(params),
                )
        return self.get_role_run(role_run_id) or {"role_run_id": role_run_id}

    def get_role_run(self, role_run_id: str) -> dict[str, Any] | None:
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT role_run_id, run_id, workforce_id, role_id, project_id, session_id,
                       status, artifact_uri, metadata_json, created_at, updated_at
                FROM workforce_role_runs
                WHERE role_run_id = ?
                LIMIT 1
                """,
                (role_run_id,),
            ).fetchone()
        if row is None:
            return None
        return self._role_run_from_row(row)

    def list_role_runs(self, *, run_id: str) -> list[dict[str, Any]]:
        with get_connection(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT role_run_id, run_id, workforce_id, role_id, project_id, session_id,
                       status, artifact_uri, metadata_json, created_at, updated_at
                FROM workforce_role_runs
                WHERE run_id = ?
                ORDER BY created_at ASC
                """,
                (run_id,),
            ).fetchall()
        return [self._role_run_from_row(row) for row in rows]

    @staticmethod
    def _role_run_from_row(row: Any) -> dict[str, Any]:
        return {
            "role_run_id": row[0],
            "run_id": row[1],
            "workforce_id": row[2],
            "role_id": row[3],
            "project_id": row[4],
            "session_id": row[5],
            "status": row[6],
            "artifact_uri": row[7] or "",
            "metadata": dict(_json_loads(row[8], {})),
            "created_at": row[9],
            "updated_at": row[10],
        }

    def create_proposal(
        self,
        *,
        workforce_id: str,
        title: str,
        kind: str = "task",
        body: str = "",
        run_id: str | None = None,
        role_id: str | None = None,
        project_id: str | None = None,
        target_type: str = "",
        target_ref: str = "",
        evidence_refs: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        status: str = "proposed",
    ) -> WorkforceProposal:
        proposal_id = f"wfp_{uuid.uuid4().hex[:12]}"
        now = utc_now()
        proposal = WorkforceProposal(
            proposal_id=proposal_id,
            workforce_id=workforce_id,
            run_id=run_id,
            role_id=role_id,
            project_id=project_id,
            kind=kind,  # type: ignore[arg-type]
            title=title,
            body=body,
            status=status,  # type: ignore[arg-type]
            target_type=target_type,
            target_ref=target_ref,
            evidence_refs=evidence_refs or [],
            metadata=metadata or {},
            created_at=now,
            updated_at=now,
        )
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO workforce_proposals (
                    proposal_id, workforce_id, run_id, role_id, project_id, kind,
                    title, body, status, target_type, target_ref, evidence_refs_json,
                    metadata_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    proposal.proposal_id,
                    proposal.workforce_id,
                    proposal.run_id,
                    proposal.role_id,
                    proposal.project_id,
                    proposal.kind,
                    proposal.title,
                    proposal.body,
                    proposal.status,
                    proposal.target_type,
                    proposal.target_ref,
                    _json_dumps(proposal.evidence_refs),
                    _json_dumps(proposal.metadata),
                    now,
                    now,
                ),
            )
        return proposal

    def list_proposals(
        self,
        *,
        workforce_id: str | None = None,
        run_id: str | None = None,
        status: str | None = None,
        kind: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        query = """
            SELECT proposal_id, workforce_id, run_id, role_id, project_id, kind,
                   title, body, status, target_type, target_ref, evidence_refs_json,
                   metadata_json, created_at, updated_at
            FROM workforce_proposals
        """
        clauses: list[str] = []
        params: list[Any] = []
        if workforce_id:
            clauses.append("workforce_id = ?")
            params.append(workforce_id)
        if run_id:
            clauses.append("run_id = ?")
            params.append(run_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY updated_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return [
            {
                "proposal_id": row[0],
                "workforce_id": row[1],
                "run_id": row[2],
                "role_id": row[3],
                "project_id": row[4],
                "kind": row[5],
                "title": row[6],
                "body": row[7],
                "status": row[8],
                "target_type": row[9],
                "target_ref": row[10],
                "evidence_refs": list(_json_loads(row[11], [])),
                "metadata": dict(_json_loads(row[12], {})),
                "created_at": row[13],
                "updated_at": row[14],
            }
            for row in rows
        ]

    def get_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT proposal_id, workforce_id, run_id, role_id, project_id, kind,
                       title, body, status, target_type, target_ref, evidence_refs_json,
                       metadata_json, created_at, updated_at
                FROM workforce_proposals
                WHERE proposal_id = ?
                """,
                (proposal_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "proposal_id": row[0],
            "workforce_id": row[1],
            "run_id": row[2],
            "role_id": row[3],
            "project_id": row[4],
            "kind": row[5],
            "title": row[6],
            "body": row[7],
            "status": row[8],
            "target_type": row[9],
            "target_ref": row[10],
            "evidence_refs": list(_json_loads(row[11], [])),
            "metadata": dict(_json_loads(row[12], {})),
            "created_at": row[13],
            "updated_at": row[14],
        }

    def update_proposal_status(
        self,
        proposal_id: str,
        *,
        status: str,
    ) -> dict[str, Any] | None:
        now = utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE workforce_proposals
                SET status = ?, updated_at = ?
                WHERE proposal_id = ?
                """,
                (status, now, proposal_id),
            )
        return self.get_proposal(proposal_id)

    def create_lesson(
        self,
        *,
        workforce_id: str,
        title: str,
        body: str = "",
        run_id: str | None = None,
        project_id: str | None = None,
        evidence_refs: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        status: str = "proposed",
    ) -> WorkforceLesson:
        lesson_id = f"wfl_{uuid.uuid4().hex[:12]}"
        now = utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO workforce_lessons (
                    lesson_id, workforce_id, run_id, project_id, title, body, status,
                    evidence_refs_json, metadata_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lesson_id,
                    workforce_id,
                    run_id,
                    project_id,
                    title,
                    body,
                    status,
                    _json_dumps(evidence_refs or []),
                    _json_dumps(metadata or {}),
                    now,
                    now,
                ),
            )
        return WorkforceLesson(
            lesson_id=lesson_id,
            workforce_id=workforce_id,
            run_id=run_id,
            project_id=project_id,
            title=title,
            body=body,
            status=status,  # type: ignore[arg-type]
            evidence_refs=evidence_refs or [],
            metadata=metadata or {},
            created_at=now,
            updated_at=now,
        )

    def list_lessons(
        self,
        *,
        workforce_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        query = """
            SELECT lesson_id, workforce_id, run_id, project_id, title, body, status,
                   evidence_refs_json, metadata_json, created_at, updated_at, promoted_at
            FROM workforce_lessons
        """
        clauses: list[str] = []
        params: list[Any] = []
        if workforce_id:
            clauses.append("workforce_id = ?")
            params.append(workforce_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY updated_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return [
            {
                "lesson_id": row[0],
                "workforce_id": row[1],
                "run_id": row[2],
                "project_id": row[3],
                "title": row[4],
                "body": row[5],
                "status": row[6],
                "evidence_refs": list(_json_loads(row[7], [])),
                "metadata": dict(_json_loads(row[8], {})),
                "created_at": row[9],
                "updated_at": row[10],
                "promoted_at": row[11],
            }
            for row in rows
        ]

    def update_lesson_status(
        self,
        lesson_id: str,
        *,
        status: str,
        promoted: bool = False,
    ) -> dict[str, Any] | None:
        now = utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE workforce_lessons
                SET status = ?, promoted_at = CASE WHEN ? THEN ? ELSE promoted_at END,
                    updated_at = ?
                WHERE lesson_id = ?
                """,
                (status, 1 if promoted else 0, now, now, lesson_id),
            )
        rows = self.list_lessons(limit=1000)
        return next((row for row in rows if row["lesson_id"] == lesson_id), None)


__all__ = ["WorkforceStore", "utc_now"]
