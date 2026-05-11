"""Project store with CRUD operations against SQLite."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from brain.db.topology import StateDatabase, resolve_db_path
from brain.projects.models import (
    CommitmentRecord,
    Milestone,
    Project,
    ProjectKnowledgeSource,
    ProjectMember,
    ProjectSessionLink,
    ScheduledTask,
)
from brain.state.db import get_connection, get_write_queue
from brain.work_graph.hooks import best_effort_sync_work_graph


def _loads_json(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def _knowledge_source_from_row(row: Any) -> ProjectKnowledgeSource:
    return ProjectKnowledgeSource(
        source_id=row[0],
        project_id=row[1],
        source_type=row[2],
        source_ref=row[3],
        title=row[4],
        summary=row[5],
        tags=list(_loads_json(row[6], [])),
        metadata=dict(_loads_json(row[7], {})),
        status=row[8],
        created_at=row[9],
        updated_at=row[10],
    )


class ProjectStore:
    """CRUD operations for projects, milestones, tasks, and commitments."""

    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.WORK)
        self._wq = get_write_queue(self.db_path)

    def create_project(
        self,
        name: str,
        description: str = "",
        priority: str = "medium",
        deadline: Optional[str] = None,
        goals: Optional[list[str]] = None,
        instructions: str = "",
        visibility: str = "private",
        knowledge_mode: str = "curated",
    ) -> Project:
        project_id = f"proj_{uuid.uuid4().hex[:12]}"
        now = datetime.now().isoformat()
        goals_json = json.dumps(goals or [])
        self._wq.execute_sync(
            "INSERT INTO projects (project_id, name, description, status, priority, deadline, instructions, visibility, knowledge_mode, goals_json, created_at, updated_at) "  # noqa: E501
            "VALUES (?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                project_id,
                name,
                description,
                priority,
                deadline,
                instructions,
                visibility,
                knowledge_mode,
                goals_json,
                now,
                now,
            ),
        )
        best_effort_sync_work_graph(self.db_path, reason="project create")
        return Project(
            project_id=project_id,
            name=name,
            description=description,
            priority=priority,
            deadline=deadline,
            instructions=instructions,
            visibility=visibility,
            knowledge_mode=knowledge_mode,
            goals=goals or [],
            created_at=now,
            updated_at=now,
        )

    def get_project(self, project_id: str) -> Optional[Project]:
        conn = get_connection(self.db_path)
        try:
            row = conn.execute(
                "SELECT project_id, name, description, status, priority, deadline, instructions, visibility, knowledge_mode, goals_json, created_at, updated_at "  # noqa: E501
                "FROM projects WHERE project_id = ?",
                (project_id,),
            ).fetchone()
            if row is None:
                return None
            milestones = self._get_milestones(conn, project_id)
            goals = json.loads(row[9]) if row[9] else []
            return Project(
                project_id=row[0],
                name=row[1],
                description=row[2],
                status=row[3],
                priority=row[4],
                deadline=row[5],
                instructions=row[6],
                visibility=row[7],
                knowledge_mode=row[8],
                goals=goals,
                milestones=milestones,
                created_at=row[10],
                updated_at=row[11],
            )
        finally:
            conn.close()

    def list_projects(self, status: Optional[str] = None) -> list[dict[str, Any]]:
        conn = get_connection(self.db_path)
        try:
            if status:
                rows = conn.execute(
                    "SELECT project_id, name, status, priority, deadline, created_at, visibility, knowledge_mode FROM projects WHERE status = ? ORDER BY created_at DESC",  # noqa: E501
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT project_id, name, status, priority, deadline, created_at, visibility, knowledge_mode FROM projects ORDER BY created_at DESC"  # noqa: E501
                ).fetchall()
            return [
                {
                    "project_id": r[0],
                    "name": r[1],
                    "status": r[2],
                    "priority": r[3],
                    "deadline": r[4],
                    "created_at": r[5],
                    "visibility": r[6],
                    "knowledge_mode": r[7],
                }
                for r in rows
            ]
        finally:
            conn.close()

    def update_project(
        self,
        project_id: str,
        status: Optional[str] = None,
        priority: Optional[str] = None,
        description: Optional[str] = None,
        deadline: Optional[str] = None,
        instructions: Optional[str] = None,
        visibility: Optional[str] = None,
        knowledge_mode: Optional[str] = None,
        goals: Optional[list[str]] = None,
    ) -> bool:
        updates: list[str] = []
        params: list[Any] = []
        if status is not None:
            updates.append("status = ?")
            params.append(status)
        if priority is not None:
            updates.append("priority = ?")
            params.append(priority)
        if description is not None:
            updates.append("description = ?")
            params.append(description)
        if deadline is not None:
            updates.append("deadline = ?")
            params.append(deadline)
        if instructions is not None:
            updates.append("instructions = ?")
            params.append(instructions)
        if visibility is not None:
            updates.append("visibility = ?")
            params.append(visibility)
        if knowledge_mode is not None:
            updates.append("knowledge_mode = ?")
            params.append(knowledge_mode)
        if goals is not None:
            updates.append("goals_json = ?")
            params.append(json.dumps(goals))
        if not updates:
            return False
        updates.append("updated_at = ?")
        params.append(datetime.now().isoformat())
        params.append(project_id)
        self._wq.execute_sync(
            f"UPDATE projects SET {', '.join(updates)} WHERE project_id = ?",
            tuple(params),
        )
        best_effort_sync_work_graph(self.db_path, reason="project update")
        return True

    # --- Project workspace metadata ---

    def add_knowledge_source(
        self,
        project_id: str,
        source_ref: str,
        *,
        source_type: str = "file",
        title: str = "",
        summary: str = "",
        tags: Optional[list[str]] = None,
        metadata: Optional[dict[str, Any]] = None,
        status: str = "active",
    ) -> ProjectKnowledgeSource:
        source_id = f"pks_{uuid.uuid4().hex[:12]}"
        now = datetime.now().isoformat()
        tags_json = json.dumps(tags or [])
        metadata_json = json.dumps(metadata or {})
        self._wq.execute_sync(
            "INSERT INTO project_knowledge_sources "
            "(source_id, project_id, source_type, source_ref, title, summary, tags_json, metadata_json, status, created_at, updated_at) "  # noqa: E501
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(project_id, source_type, source_ref) DO UPDATE SET "
            "title = excluded.title, summary = excluded.summary, tags_json = excluded.tags_json, "
            "metadata_json = excluded.metadata_json, status = excluded.status, updated_at = excluded.updated_at",  # noqa: E501
            (
                source_id,
                project_id,
                source_type,
                source_ref,
                title,
                summary,
                tags_json,
                metadata_json,
                status,
                now,
                now,
            ),
        )
        row = self._knowledge_source_by_ref(project_id, source_type, source_ref)
        if row is not None:
            return row
        return ProjectKnowledgeSource(
            source_id=source_id,
            project_id=project_id,
            source_type=source_type,
            source_ref=source_ref,
            title=title,
            summary=summary,
            tags=tags or [],
            metadata=metadata or {},
            status=status,
            created_at=now,
            updated_at=now,
        )

    def _knowledge_source_by_ref(
        self, project_id: str, source_type: str, source_ref: str
    ) -> ProjectKnowledgeSource | None:
        conn = get_connection(self.db_path)
        try:
            row = conn.execute(
                "SELECT source_id, project_id, source_type, source_ref, title, summary, tags_json, metadata_json, status, created_at, updated_at "  # noqa: E501
                "FROM project_knowledge_sources WHERE project_id = ? AND source_type = ? AND source_ref = ?",  # noqa: E501
                (project_id, source_type, source_ref),
            ).fetchone()
            return _knowledge_source_from_row(row) if row is not None else None
        finally:
            conn.close()

    def list_knowledge_sources(
        self,
        project_id: str,
        *,
        status: Optional[str] = "active",
    ) -> list[dict[str, Any]]:
        conn = get_connection(self.db_path)
        try:
            if status:
                rows = conn.execute(
                    "SELECT source_id, project_id, source_type, source_ref, title, summary, tags_json, metadata_json, status, created_at, updated_at "  # noqa: E501
                    "FROM project_knowledge_sources WHERE project_id = ? AND status = ? ORDER BY updated_at DESC",  # noqa: E501
                    (project_id, status),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT source_id, project_id, source_type, source_ref, title, summary, tags_json, metadata_json, status, created_at, updated_at "  # noqa: E501
                    "FROM project_knowledge_sources WHERE project_id = ? ORDER BY updated_at DESC",
                    (project_id,),
                ).fetchall()
            return [_knowledge_source_from_row(row).model_dump() for row in rows]
        finally:
            conn.close()

    def update_knowledge_source_status(
        self,
        source_id: str,
        *,
        status: str,
    ) -> bool:
        now = datetime.now().isoformat()
        self._wq.execute_sync(
            "UPDATE project_knowledge_sources SET status = ?, updated_at = ? WHERE source_id = ?",
            (status, now, source_id),
        )
        return True

    def add_member(
        self,
        project_id: str,
        member_id: str,
        *,
        display_name: str = "",
        role: str = "can_use",
        status: str = "active",
    ) -> ProjectMember:
        now = datetime.now().isoformat()
        self._wq.execute_sync(
            "INSERT INTO project_members "
            "(project_id, member_id, display_name, role, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(project_id, member_id) DO UPDATE SET "
            "display_name = excluded.display_name, role = excluded.role, status = excluded.status, updated_at = excluded.updated_at",  # noqa: E501
            (project_id, member_id, display_name, role, status, now, now),
        )
        return ProjectMember(
            project_id=project_id,
            member_id=member_id,
            display_name=display_name,
            role=role,
            status=status,
            created_at=now,
            updated_at=now,
        )

    def list_members(
        self,
        project_id: str,
        *,
        status: Optional[str] = "active",
    ) -> list[dict[str, Any]]:
        conn = get_connection(self.db_path)
        try:
            if status:
                rows = conn.execute(
                    "SELECT project_id, member_id, display_name, role, status, created_at, updated_at "  # noqa: E501
                    "FROM project_members WHERE project_id = ? AND status = ? ORDER BY member_id",
                    (project_id, status),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT project_id, member_id, display_name, role, status, created_at, updated_at "  # noqa: E501
                    "FROM project_members WHERE project_id = ? ORDER BY member_id",
                    (project_id,),
                ).fetchall()
            return [
                ProjectMember(
                    project_id=row[0],
                    member_id=row[1],
                    display_name=row[2],
                    role=row[3],
                    status=row[4],
                    created_at=row[5],
                    updated_at=row[6],
                ).model_dump()
                for row in rows
            ]
        finally:
            conn.close()

    def link_session(
        self,
        project_id: str,
        session_id: str,
        *,
        title: str = "",
        role: str = "chat",
        metadata: Optional[dict[str, Any]] = None,
    ) -> ProjectSessionLink:
        now = datetime.now().isoformat()
        metadata_json = json.dumps(metadata or {})
        self._wq.execute_sync(
            "INSERT INTO project_sessions "
            "(project_id, session_id, title, role, metadata_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(project_id, session_id) DO UPDATE SET "
            "title = excluded.title, role = excluded.role, metadata_json = excluded.metadata_json, updated_at = excluded.updated_at",  # noqa: E501
            (project_id, session_id, title, role, metadata_json, now, now),
        )
        return ProjectSessionLink(
            project_id=project_id,
            session_id=session_id,
            title=title,
            role=role,
            metadata=metadata or {},
            created_at=now,
            updated_at=now,
        )

    def list_sessions(self, project_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        conn = get_connection(self.db_path)
        try:
            rows = conn.execute(
                "SELECT project_id, session_id, title, role, metadata_json, created_at, updated_at "
                "FROM project_sessions WHERE project_id = ? ORDER BY updated_at DESC LIMIT ?",
                (project_id, max(1, int(limit))),
            ).fetchall()
            return [
                ProjectSessionLink(
                    project_id=row[0],
                    session_id=row[1],
                    title=row[2],
                    role=row[3],
                    metadata=json.loads(row[4] or "{}"),
                    created_at=row[5],
                    updated_at=row[6],
                ).model_dump()
                for row in rows
            ]
        finally:
            conn.close()

    def workspace_payload(self, project_id: str, *, session_limit: int = 20) -> dict[str, Any]:
        project = self.get_project(project_id)
        if project is None:
            raise KeyError(project_id)
        knowledge = self.list_knowledge_sources(project_id, status="active")
        members = self.list_members(project_id, status="active")
        sessions = self.list_sessions(project_id, limit=session_limit)
        return {
            "project": project.to_dict(),
            "knowledge_sources": knowledge,
            "members": members,
            "sessions": sessions,
            "summary": {
                "knowledge_source_count": len(knowledge),
                "member_count": len(members),
                "linked_session_count": len(sessions),
                "has_instructions": bool(project.instructions.strip()),
            },
        }

    def add_milestone(
        self,
        project_id: str,
        title: str,
        due_date: Optional[str] = None,
    ) -> Milestone:
        milestone_id = f"ms_{uuid.uuid4().hex[:12]}"
        now = datetime.now().isoformat()
        self._wq.execute_sync(
            "INSERT INTO project_milestones (milestone_id, project_id, title, status, due_date, created_at) "  # noqa: E501
            "VALUES (?, ?, ?, 'pending', ?, ?)",
            (milestone_id, project_id, title, due_date, now),
        )
        return Milestone(
            milestone_id=milestone_id,
            project_id=project_id,
            title=title,
            due_date=due_date,
            created_at=now,
        )

    def _get_milestones(self, conn, project_id: str) -> list[Milestone]:
        rows = conn.execute(
            "SELECT milestone_id, project_id, title, status, due_date, completed_at, created_at "
            "FROM project_milestones WHERE project_id = ? ORDER BY created_at",
            (project_id,),
        ).fetchall()
        return [
            Milestone(
                milestone_id=r[0],
                project_id=r[1],
                title=r[2],
                status=r[3],
                due_date=r[4],
                completed_at=r[5],
                created_at=r[6],
            )
            for r in rows
        ]

    # --- Scheduled tasks ---

    def create_task(
        self,
        title: str,
        description: str = "",
        priority: str = "medium",
        due_date: Optional[str] = None,
        recurrence: Optional[str] = None,
        project_id: Optional[str] = None,
        owner: str = "",
        owner_person_id: Optional[str] = None,
    ) -> ScheduledTask:
        task_id = f"task_{uuid.uuid4().hex[:12]}"
        now = datetime.now().isoformat()
        self._wq.execute_sync(
            "INSERT INTO scheduled_tasks (task_id, title, description, status, priority, due_date, recurrence, project_id, owner, owner_person_id, created_at) "  # noqa: E501
            "VALUES (?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?)",
            (
                task_id,
                title,
                description,
                priority,
                due_date,
                recurrence,
                project_id,
                owner,
                owner_person_id,
                now,
            ),
        )
        best_effort_sync_work_graph(self.db_path, reason="task create")
        return ScheduledTask(
            task_id=task_id,
            title=title,
            description=description,
            priority=priority,
            due_date=due_date,
            recurrence=recurrence,
            project_id=project_id,
            owner=owner,
            owner_person_id=owner_person_id,
            created_at=now,
        )

    def list_tasks(
        self,
        status: Optional[str] = None,
        project_id: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        conn = get_connection(self.db_path)
        try:
            conditions: list[str] = []
            params: list[Any] = []
            if status:
                conditions.append("status = ?")
                params.append(status)
            if project_id:
                conditions.append("project_id = ?")
                params.append(project_id)
            where = " WHERE " + " AND ".join(conditions) if conditions else ""
            rows = conn.execute(
                f"SELECT task_id, title, description, status, priority, due_date, recurrence, project_id, owner, owner_person_id, created_at FROM scheduled_tasks{where} ORDER BY created_at DESC",  # noqa: E501
                tuple(params),
            ).fetchall()
            return [
                {
                    "task_id": r[0],
                    "title": r[1],
                    "description": r[2],
                    "status": r[3],
                    "priority": r[4],
                    "due_date": r[5],
                    "recurrence": r[6],
                    "project_id": r[7],
                    "owner": r[8],
                    "owner_person_id": r[9],
                    "created_at": r[10],
                }
                for r in rows
            ]
        finally:
            conn.close()

    def update_task(self, task_id: str, status: Optional[str] = None) -> bool:
        if status is None:
            return False
        self._wq.execute_sync(
            "UPDATE scheduled_tasks SET status = ? WHERE task_id = ?",
            (status, task_id),
        )
        best_effort_sync_work_graph(self.db_path, reason="task update")
        return True

    # --- Commitments ---

    def create_commitment(
        self,
        title: str,
        *,
        task_id: Optional[str] = None,
        status: str = "open",
        priority: str = "medium",
        due_date: Optional[str] = None,
        project_id: Optional[str] = None,
        owner: str = "",
        owner_person_id: Optional[str] = None,
        origin_type: str = "",
        origin_ref: str = "",
        notes: str = "",
        metadata: Optional[dict[str, Any]] = None,
    ) -> CommitmentRecord:
        commitment_id = f"com_{uuid.uuid4().hex[:12]}"
        now = datetime.now().isoformat()
        metadata_json = json.dumps(metadata or {})
        self._wq.execute_sync(
            "INSERT INTO commitments (commitment_id, task_id, title, status, priority, due_date, project_id, owner, owner_person_id, origin_type, origin_ref, notes, metadata_json, created_at, updated_at) "  # noqa: E501
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                commitment_id,
                task_id,
                title,
                status,
                priority,
                due_date,
                project_id,
                owner,
                owner_person_id,
                origin_type,
                origin_ref,
                notes,
                metadata_json,
                now,
                now,
            ),
        )
        best_effort_sync_work_graph(self.db_path, reason="commitment create")
        return CommitmentRecord(
            commitment_id=commitment_id,
            task_id=task_id,
            title=title,
            status=status,
            priority=priority,
            due_date=due_date,
            project_id=project_id,
            owner=owner,
            owner_person_id=owner_person_id,
            origin_type=origin_type,
            origin_ref=origin_ref,
            notes=notes,
            metadata=metadata or {},
            created_at=now,
            updated_at=now,
        )

    def get_commitment(self, commitment_id: str) -> Optional[CommitmentRecord]:
        conn = get_connection(self.db_path)
        try:
            row = conn.execute(
                "SELECT commitment_id, task_id, title, status, priority, due_date, project_id, owner, owner_person_id, origin_type, origin_ref, notes, metadata_json, created_at, updated_at "  # noqa: E501
                "FROM commitments WHERE commitment_id = ?",
                (commitment_id,),
            ).fetchone()
            if row is None:
                return None
            return CommitmentRecord(
                commitment_id=row[0],
                task_id=row[1],
                title=row[2],
                status=row[3],
                priority=row[4],
                due_date=row[5],
                project_id=row[6],
                owner=row[7],
                owner_person_id=row[8],
                origin_type=row[9],
                origin_ref=row[10],
                notes=row[11],
                metadata=json.loads(row[12] or "{}"),
                created_at=row[13],
                updated_at=row[14],
            )
        finally:
            conn.close()

    def list_commitments(
        self,
        *,
        status: Optional[str] = None,
        project_id: Optional[str] = None,
        origin_type: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        conn = get_connection(self.db_path)
        try:
            conditions: list[str] = []
            params: list[Any] = []
            if status:
                conditions.append("status = ?")
                params.append(status)
            if project_id:
                conditions.append("project_id = ?")
                params.append(project_id)
            if origin_type:
                conditions.append("origin_type = ?")
                params.append(origin_type)
            where = " WHERE " + " AND ".join(conditions) if conditions else ""
            rows = conn.execute(
                "SELECT commitment_id, task_id, title, status, priority, due_date, project_id, owner, owner_person_id, origin_type, origin_ref, notes, metadata_json, created_at, updated_at "  # noqa: E501
                f"FROM commitments{where} ORDER BY created_at DESC",
                tuple(params),
            ).fetchall()
            return [
                {
                    "commitment_id": r[0],
                    "task_id": r[1],
                    "title": r[2],
                    "status": r[3],
                    "priority": r[4],
                    "due_date": r[5],
                    "project_id": r[6],
                    "owner": r[7],
                    "owner_person_id": r[8],
                    "origin_type": r[9],
                    "origin_ref": r[10],
                    "notes": r[11],
                    "metadata": json.loads(r[12] or "{}"),
                    "created_at": r[13],
                    "updated_at": r[14],
                }
                for r in rows
            ]
        finally:
            conn.close()

    def update_commitment(
        self,
        commitment_id: str,
        *,
        status: Optional[str] = None,
        notes: Optional[str] = None,
        metadata_patch: Optional[dict[str, Any]] = None,
    ) -> bool:
        existing = self.get_commitment(commitment_id)
        if existing is None:
            return False

        updates: list[str] = []
        params: list[Any] = []
        if status is not None:
            updates.append("status = ?")
            params.append(status)
        if notes is not None:
            updates.append("notes = ?")
            params.append(notes)
        if metadata_patch:
            merged = dict(existing.metadata)
            merged.update(metadata_patch)
            updates.append("metadata_json = ?")
            params.append(json.dumps(merged))
        if not updates:
            return False

        updates.append("updated_at = ?")
        params.append(datetime.now().isoformat())
        params.append(commitment_id)
        self._wq.execute_sync(
            f"UPDATE commitments SET {', '.join(updates)} WHERE commitment_id = ?",
            tuple(params),
        )

        if status is not None:
            commitment = existing
            if commitment and commitment.task_id:
                task_status = {
                    "open": "pending",
                    "in_progress": "in_progress",
                    "done": "done",
                    "dropped": "cancelled",
                }.get(status, status)
                self._wq.execute_sync(
                    "UPDATE scheduled_tasks SET status = ? WHERE task_id = ?",
                    (task_status, commitment.task_id),
                )

        best_effort_sync_work_graph(self.db_path, reason="commitment update")
        return True

    # ------------------------------------------------------------------
    # Project dependencies
    # ------------------------------------------------------------------

    def list_dependencies(self, project_id: str | None = None) -> list[dict[str, Any]]:
        """Return project dependency rows. If *project_id* given, returns only
        rows where that project is the from or to end of a dependency."""
        conn = get_connection(self.db_path)
        try:
            tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_dependencies' LIMIT 1"  # noqa: E501
            ).fetchone()
            if tbl is None:
                return []
            if project_id:
                rows = conn.execute(
                    "SELECT from_id, to_id, created_at FROM project_dependencies "
                    "WHERE from_id = ? OR to_id = ?",
                    (project_id, project_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT from_id, to_id, created_at FROM project_dependencies"
                ).fetchall()
            return [{"from_id": r[0], "to_id": r[1], "created_at": r[2]} for r in rows]
        except Exception:
            return []
        finally:
            conn.close()

    def add_dependency(self, from_project_id: str, to_project_id: str) -> None:
        """Record that *from_project_id* depends on *to_project_id*."""
        now = datetime.now().isoformat()
        self._wq.execute_sync(
            "INSERT OR IGNORE INTO project_dependencies (from_id, to_id, created_at) VALUES (?, ?, ?)",  # noqa: E501
            (from_project_id, to_project_id, now),
        )
        best_effort_sync_work_graph(self.db_path, reason="project dependency added")
