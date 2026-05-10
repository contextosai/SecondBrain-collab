"""Asana connector — read tasks and projects via the Asana REST API.

Usage::

    connector = AsanaConnector.from_env()
    tasks = connector.list_my_tasks()
    projects = connector.list_projects(workspace_gid="...")
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

CONNECTOR_NAME = "asana"

_MISSING_SDK = "Asana connector requires httpx.\nInstall with:  pip install httpx"

_API_BASE = "https://app.asana.com/api/1.0"

try:
    import httpx as _httpx

    _HTTPX_AVAILABLE = True
except ImportError:
    _HTTPX_AVAILABLE = False


@dataclass
class AsanaTask:
    gid: str
    name: str
    notes: str
    completed: bool
    due_on: str
    assignee: str
    project_names: list[str] = field(default_factory=list)
    permalink_url: str = ""
    tags: list[str] = field(default_factory=list)


@dataclass
class AsanaProject:
    gid: str
    name: str
    status: str
    notes: str
    permalink_url: str = ""
    workspace: str = ""


class AsanaAuthError(Exception):
    pass


class AsanaConnector:
    """Read Asana tasks and projects via the REST API (Personal Access Token)."""

    def __init__(self, pat: str | None = None) -> None:
        self._pat = pat or os.environ.get("ASANA_PAT", "")

    @classmethod
    def from_env(cls) -> "AsanaConnector":
        return cls()

    @classmethod
    def from_settings(cls, settings: Any) -> "AsanaConnector":
        pat = os.environ.get(settings.pat_env, "")
        return cls(pat=pat)

    def _headers(self) -> dict[str, str]:
        if not self._pat:
            raise AsanaAuthError(
                "Asana personal access token missing.\n"
                "Set ASANA_PAT in your environment or run: sb asana auth"
            )
        return {
            "Authorization": f"Bearer {self._pat}",
            "Accept": "application/json",
        }

    def _get(self, path: str, params: dict | None = None) -> Any:
        if not _HTTPX_AVAILABLE:
            raise ImportError(_MISSING_SDK)
        url = f"{_API_BASE}{path}"
        resp = _httpx.get(url, headers=self._headers(), params=params or {}, timeout=30)
        resp.raise_for_status()
        return resp.json().get("data", {})

    def me(self) -> dict[str, Any]:
        """Return the authenticated user."""
        return self._get("/users/me")

    def list_workspaces(self) -> list[dict[str, Any]]:
        result = self._get("/workspaces")
        return result if isinstance(result, list) else []

    def list_my_tasks(
        self,
        workspace_gid: str = "",
        completed_since: str = "now",
        limit: int = 50,
    ) -> list[AsanaTask]:
        """Return tasks assigned to me, incomplete by default."""
        user_data = self.me()
        user_gid = user_data.get("gid", "")

        if not workspace_gid:
            workspaces = self.list_workspaces()
            workspace_gid = workspaces[0]["gid"] if workspaces else ""

        if not workspace_gid or not user_gid:
            return []

        params = {
            "assignee": user_gid,
            "workspace": workspace_gid,
            "completed_since": completed_since,
            "limit": limit,
            "opt_fields": (
                "gid,name,notes,completed,due_on,assignee.name,"
                "memberships.project.name,permalink_url,tags.name"
            ),
        }
        result = self._get("/tasks", params)
        tasks = []
        for item in result if isinstance(result, list) else []:
            tasks.append(
                AsanaTask(
                    gid=item.get("gid", ""),
                    name=item.get("name", ""),
                    notes=item.get("notes", "") or "",
                    completed=item.get("completed", False),
                    due_on=item.get("due_on", "") or "",
                    assignee=(item.get("assignee") or {}).get("name", ""),
                    project_names=[
                        m.get("project", {}).get("name", "")
                        for m in item.get("memberships", [])
                        if m.get("project")
                    ],
                    permalink_url=item.get("permalink_url", ""),
                    tags=[t.get("name", "") for t in item.get("tags", [])],
                )
            )
        return tasks

    def list_projects(self, workspace_gid: str = "", limit: int = 30) -> list[AsanaProject]:
        """Return projects in the workspace."""
        if not workspace_gid:
            workspaces = self.list_workspaces()
            workspace_gid = workspaces[0]["gid"] if workspaces else ""
        if not workspace_gid:
            return []

        params = {
            "workspace": workspace_gid,
            "limit": limit,
            "opt_fields": "gid,name,current_status.text,notes,permalink_url",
        }
        result = self._get("/projects", params)
        projects = []
        for item in result if isinstance(result, list) else []:
            projects.append(
                AsanaProject(
                    gid=item.get("gid", ""),
                    name=item.get("name", ""),
                    status=(item.get("current_status") or {}).get("text", ""),
                    notes=item.get("notes", "") or "",
                    permalink_url=item.get("permalink_url", ""),
                    workspace=workspace_gid,
                )
            )
        return projects

    def to_markdown(self, tasks: list[AsanaTask]) -> str:
        """Convert tasks to markdown for ingest."""
        lines = ["# Asana Tasks\n"]
        for task in tasks:
            status = "✅" if task.completed else "⬜"
            lines.append(f"## {status} {task.name}")
            if task.project_names:
                lines.append(f"- **Project**: {', '.join(task.project_names)}")
            if task.due_on:
                lines.append(f"- **Due**: {task.due_on}")
            if task.assignee:
                lines.append(f"- **Assignee**: {task.assignee}")
            if task.tags:
                lines.append(f"- **Tags**: {', '.join(task.tags)}")
            if task.permalink_url:
                lines.append(f"- **URL**: {task.permalink_url}")
            if task.notes:
                lines.append(f"\n{task.notes[:400]}")
            lines.append("")
        return "\n".join(lines)
