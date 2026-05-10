"""Task-facing workspace/worktree manager built on top of GitOps."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.agent.instructions import find_repo_root
from brain.autotune.gitops import GitOps, WorkspaceHandle
from brain.tasks.planner import TaskPlanner

from .workspace_models import TaskWorkspaceCleanupResult, TaskWorkspaceRecord
from .workspace_store import TaskWorkspaceStore


class TaskWorkspaceManager:
    """Prepare, inspect, reuse, and cleanup isolated task workspaces."""

    def __init__(
        self,
        *,
        repo_root: Path,
        db_path: Path,
        event_log: Any | None = None,
    ) -> None:
        resolved_root = Path(repo_root).resolve()
        self.repo_root = find_repo_root(resolved_root) or resolved_root
        self.db_path = Path(db_path)
        self.event_log = event_log
        self.store = TaskWorkspaceStore(self.db_path)
        self.gitops = GitOps(self.repo_root)
        self.planner = TaskPlanner(self.db_path)
        self.state_dir = self.store.db_path.parent

    def prepare(
        self,
        *,
        task_graph_id: str,
        permission_mode: str = "ask",
        sandbox_mode: str = "workspace-write",
    ) -> TaskWorkspaceRecord:
        existing = self.store.get_active_by_task_graph(task_graph_id)
        if existing is not None and existing.workspace_path.exists():
            self._record(
                "task.workspace.reused",
                task_graph_id=task_graph_id,
                workspace=existing,
                payload={"workspace_path": str(existing.workspace_path)},
            )
            self.store.record_event(
                workspace_id=existing.workspace_id,
                task_graph_id=task_graph_id,
                event_type="reused",
                payload={"workspace_path": str(existing.workspace_path)},
            )
            return existing

        if existing is not None and not existing.workspace_path.exists():
            missing = existing.model_copy(update={"status": "missing"})
            self.store.upsert(missing)

        graph = self.planner.load(task_graph_id)
        if graph is None:
            raise ValueError(f"Task graph not found: {task_graph_id}")

        git_root = self.gitops.git_root()
        dry_run = True
        base_ref = "workspace-snapshot"
        if git_root:
            base_ref = self.gitops.current_commit()
            dry_run = not self.gitops.is_clean()

        workspace = self.gitops.create_workspace(
            lane="task",
            run_id=task_graph_id,
            base_ref=base_ref,
            dry_run=dry_run,
        )
        artifact_root = self.state_dir / "artifacts" / "tasks" / task_graph_id
        artifact_root.mkdir(parents=True, exist_ok=True)
        record = TaskWorkspaceRecord(
            workspace_id=f"tws_{uuid4().hex[:12]}",
            task_graph_id=task_graph_id,
            goal=graph.goal,
            workspace_path=workspace.path,
            artifact_root=artifact_root,
            base_ref=workspace.base_ref,
            branch=workspace.branch,
            dry_run=workspace.dry_run,
            permission_mode=permission_mode,
            sandbox_mode=sandbox_mode,
            metadata={
                "repo_root": str(self.repo_root),
                "git_root": git_root or "",
                "workspace_required": any(step.write_action for step in graph.steps),
                "workspace_reason": "dirty_repo_temp_copy"
                if dry_run and git_root
                else ("git_worktree" if git_root else "local_temp_copy"),
            },
        )
        stored = self.store.upsert(record)
        self.store.record_event(
            workspace_id=stored.workspace_id,
            task_graph_id=task_graph_id,
            event_type="prepared",
            payload=stored.model_dump(mode="json"),
        )
        self._record(
            "task.workspace.prepared",
            task_graph_id=task_graph_id,
            workspace=stored,
            payload={
                "workspace_path": str(stored.workspace_path),
                "dry_run": stored.dry_run,
                "sandbox_mode": stored.sandbox_mode,
            },
        )
        return stored

    def get(self, *, task_graph_id: str) -> TaskWorkspaceRecord | None:
        return self.store.get_active_by_task_graph(task_graph_id)

    def list(self, *, active_only: bool = False, limit: int = 100) -> list[TaskWorkspaceRecord]:
        return self.store.list(active_only=active_only, limit=limit)

    def cleanup(self, *, task_graph_id: str) -> TaskWorkspaceCleanupResult:
        existing = self.store.get_active_by_task_graph(task_graph_id)
        if existing is None:
            return TaskWorkspaceCleanupResult(
                task_graph_id=task_graph_id,
                status="not_found",
                detail="No active task workspace found.",
            )

        workspace_path = existing.workspace_path
        status = "released"
        detail = "Workspace removed."
        if not workspace_path.exists():
            status = "missing"
            detail = "Workspace path was already missing."
        else:
            handle = WorkspaceHandle(
                path=workspace_path,
                base_ref=existing.base_ref,
                dry_run=existing.dry_run,
                branch=existing.branch,
            )
            try:
                self.gitops.cleanup_workspace(handle)
            except Exception as exc:  # noqa: BLE001
                status = "leaked"
                detail = str(exc)

        updated = existing.model_copy(
            update={
                "status": status,
                "released_at": TaskWorkspaceCleanupResult(task_graph_id=task_graph_id).released_at,
            }
        )
        updated = self.store.upsert(updated)
        payload = {
            "workspace_path": str(workspace_path),
            "status": status,
            "detail": detail,
        }
        self.store.record_event(
            workspace_id=updated.workspace_id,
            task_graph_id=task_graph_id,
            event_type="cleaned",
            payload=payload,
        )
        self._record(
            "task.workspace.cleaned",
            task_graph_id=task_graph_id,
            workspace=updated,
            payload=payload,
        )
        return TaskWorkspaceCleanupResult(
            task_graph_id=task_graph_id,
            workspace_id=updated.workspace_id,
            status=status,
            cleaned_path=str(workspace_path),
            released_at=str(updated.released_at or ""),
            detail=detail,
        )

    def _record(
        self,
        event_type: str,
        *,
        task_graph_id: str,
        workspace: TaskWorkspaceRecord,
        payload: dict[str, Any],
    ) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type=event_type,
            actor="agent",
            session_id=task_graph_id,
            inputs={
                "task_graph_id": task_graph_id,
                "workspace_id": workspace.workspace_id,
            },
            outputs=payload,
            status="completed",
        )
