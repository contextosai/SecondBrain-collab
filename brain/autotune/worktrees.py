"""Managed worktree leases and recovery for autotune workers."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from brain.autotune.gitops import GitOps, WorkspaceHandle
from brain.autotune.schemas import WorktreeLease
from brain.autotune.store import AutotuneStore


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class ManagedWorkspace:
    workspace: WorkspaceHandle
    lease: WorktreeLease


class WorktreeManager:
    """Coordinate isolated worker workspaces with SQLite-backed leases."""

    def __init__(
        self,
        *,
        gitops: GitOps,
        store: AutotuneStore,
        global_limit: int = 4,
    ) -> None:
        self.gitops = gitops
        self.store = store
        self.global_limit = max(global_limit, 1)

    def prepare_workspace(
        self,
        *,
        lane: str,
        run_id: str,
        base_ref: str,
        dry_run: bool,
        lane_limit: int,
        session_id: str | None = None,
        worker_id: str | None = None,
    ) -> ManagedWorkspace:
        lease = WorktreeLease(
            lease_id=f"lease-{uuid.uuid4().hex[:12]}",
            lane=lane,
            run_id=run_id,
            session_id=session_id,
            parent_commit=base_ref,
            dry_run=dry_run,
            worker_id=worker_id,
        )
        self.store.acquire_worktree_lease(
            lease, global_limit=self.global_limit, lane_limit=max(lane_limit, 1)
        )
        try:
            workspace = self.gitops.create_workspace(
                lane=lane,
                run_id=run_id,
                base_ref=base_ref,
                dry_run=dry_run,
            )
            updated = lease.model_copy(
                update={
                    "worktree_path": str(workspace.path),
                    "branch": workspace.branch,
                    "worker_id": worker_id,
                }
            )
            self.store.update_worktree_lease(updated)
            return ManagedWorkspace(workspace=workspace, lease=updated)
        except Exception:
            leaked = lease.model_copy(update={"status": "leaked", "released_at": _utc_now()})
            self.store.update_worktree_lease(leaked)
            raise

    def cleanup_workspace(self, managed: ManagedWorkspace, *, leaked: bool = False) -> None:
        status = "leaked" if leaked else "released"
        lease = managed.lease.model_copy(update={"status": status, "released_at": _utc_now()})
        try:
            self.gitops.cleanup_workspace(managed.workspace)
        finally:
            self.store.update_worktree_lease(lease)

    def recover_leaked_worktrees(self) -> list[str]:
        repairs: list[str] = []
        active = {
            lease.worktree_path: lease
            for lease in self.store.list_worktree_leases(active_only=True)
            if lease.worktree_path
        }
        for lease in active.values():
            if lease.worktree_path and not self._path_exists(lease.worktree_path):
                leaked = lease.model_copy(update={"status": "leaked", "released_at": _utc_now()})
                self.store.update_worktree_lease(leaked)
                repairs.append(f"marked-leaked:{lease.lease_id}")
        known_paths = set(active)
        for entry in self.gitops.list_worktrees():
            path = str(entry.get("worktree", "")).strip()
            if not path or path == str(self.gitops.repo_root):
                continue
            if "sb-autotune-" not in path:
                continue
            if path in known_paths:
                continue
            try:
                self.gitops.cleanup_workspace(
                    WorkspaceHandle(
                        path=Path(path),
                        base_ref=str(entry.get("HEAD", "")),
                        dry_run=False,
                    )
                )
                repairs.append(f"removed-dangling:{path}")
            except Exception:
                repairs.append(f"failed-dangling:{path}")
        return repairs

    @staticmethod
    def _path_exists(path: str) -> bool:
        return Path(path).exists()
