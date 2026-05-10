"""Linear connector — read issues and projects via the Linear GraphQL API.

Usage::

    connector = LinearConnector.from_env()
    issues = connector.list_issues(states=["Todo", "In Progress"])
    teams = connector.list_teams()
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

CONNECTOR_NAME = "linear"

_MISSING_SDK = "Linear connector requires httpx.\nInstall with:  pip install httpx"

_API_URL = "https://api.linear.app/graphql"

try:
    import httpx as _httpx

    _HTTPX_AVAILABLE = True
except ImportError:
    _HTTPX_AVAILABLE = False


@dataclass
class LinearIssue:
    id: str
    identifier: str  # e.g. "ENG-123"
    title: str
    state: str
    priority: int  # 0=none, 1=urgent, 2=high, 3=medium, 4=low
    assignee: str
    team: str
    url: str
    description: str = ""
    due_date: str = ""
    created_at: str = ""
    updated_at: str = ""
    labels: list[str] = field(default_factory=list)


@dataclass
class LinearProject:
    id: str
    name: str
    state: str
    progress: float
    team_names: list[str] = field(default_factory=list)
    description: str = ""


class LinearAuthError(Exception):
    pass


class LinearConnector:
    """Read Linear issues and projects via the GraphQL API."""

    def __init__(self, api_key: str | None = None) -> None:
        self._api_key = api_key or os.environ.get("LINEAR_API_KEY", "")

    @classmethod
    def from_env(cls) -> "LinearConnector":
        return cls()

    @classmethod
    def from_settings(cls, settings: Any) -> "LinearConnector":
        key = os.environ.get(settings.api_key_env, "")
        return cls(api_key=key)

    def _headers(self) -> dict[str, str]:
        if not self._api_key:
            raise LinearAuthError(
                "Linear API key missing.\n"
                "Set LINEAR_API_KEY in your environment or run: sb linear auth"
            )
        return {
            "Content-Type": "application/json",
            "Authorization": self._api_key,
        }

    def _query(self, gql: str, variables: dict | None = None) -> dict[str, Any]:
        if not _HTTPX_AVAILABLE:
            raise ImportError(_MISSING_SDK)
        payload: dict[str, Any] = {"query": gql}
        if variables:
            payload["variables"] = variables
        resp = _httpx.post(_API_URL, json=payload, headers=self._headers(), timeout=30)
        resp.raise_for_status()
        data = resp.json()
        if "errors" in data:
            raise RuntimeError(f"Linear GraphQL error: {data['errors']}")
        return data.get("data", {})

    def list_issues(
        self,
        states: list[str] | None = None,
        assignee_me: bool = False,
        limit: int = 50,
        team_key: str | None = None,
    ) -> list[LinearIssue]:
        """Return issues, optionally filtered by state or team."""
        filters: list[str] = []
        if states:
            state_list = ", ".join(f'"{s}"' for s in states)
            filters.append(f"state: {{ name: {{ in: [{state_list}] }} }}")
        if assignee_me:
            filters.append("assignee: { isMe: { eq: true } }")
        if team_key:
            filters.append(f'team: {{ key: {{ eq: "{team_key}" }} }}')

        filter_str = "{" + ", ".join(filters) + "}" if filters else "{}"
        gql = f"""
        query {{
          issues(first: {limit}, filter: {filter_str}) {{
            nodes {{
              id
              identifier
              title
              description
              dueDate
              createdAt
              updatedAt
              priority
              url
              state {{ name }}
              assignee {{ name }}
              team {{ name }}
              labels {{ nodes {{ name }} }}
            }}
          }}
        }}
        """
        data = self._query(gql)
        issues = []
        for node in data.get("issues", {}).get("nodes", []):
            issues.append(
                LinearIssue(
                    id=node.get("id", ""),
                    identifier=node.get("identifier", ""),
                    title=node.get("title", ""),
                    state=(node.get("state") or {}).get("name", ""),
                    priority=node.get("priority", 0),
                    assignee=(node.get("assignee") or {}).get("name", ""),
                    team=(node.get("team") or {}).get("name", ""),
                    url=node.get("url", ""),
                    description=node.get("description", "") or "",
                    due_date=node.get("dueDate", "") or "",
                    created_at=node.get("createdAt", "") or "",
                    updated_at=node.get("updatedAt", "") or "",
                    labels=[
                        label_node["name"]
                        for label_node in (node.get("labels") or {}).get("nodes", [])
                    ],
                )
            )
        return issues

    def list_teams(self) -> list[dict[str, Any]]:
        gql = """
        query { teams { nodes { id name key } } }
        """
        data = self._query(gql)
        return data.get("teams", {}).get("nodes", [])

    def list_projects(self, limit: int = 20) -> list[LinearProject]:
        gql = f"""
        query {{
          projects(first: {limit}) {{
            nodes {{
              id name state progress description
              teams {{ nodes {{ name }} }}
            }}
          }}
        }}
        """
        data = self._query(gql)
        projects = []
        for node in data.get("projects", {}).get("nodes", []):
            projects.append(
                LinearProject(
                    id=node.get("id", ""),
                    name=node.get("name", ""),
                    state=node.get("state", ""),
                    progress=float(node.get("progress", 0) or 0),
                    team_names=[t["name"] for t in (node.get("teams") or {}).get("nodes", [])],
                    description=node.get("description", "") or "",
                )
            )
        return projects

    def me(self) -> dict[str, Any]:
        """Return the authenticated user's info."""
        gql = "query { viewer { id name email } }"
        data = self._query(gql)
        return data.get("viewer", {})

    def to_markdown(self, issues: list[LinearIssue]) -> str:
        """Convert a list of issues to markdown for ingest."""
        lines = ["# Linear Issues\n"]
        for issue in issues:
            pri = {0: "", 1: "🔴 Urgent", 2: "🟠 High", 3: "🟡 Medium", 4: "🟢 Low"}.get(
                issue.priority, ""
            )
            lines.append(f"## [{issue.identifier}] {issue.title}")
            lines.append(f"- **State**: {issue.state}  **Priority**: {pri}")
            lines.append(f"- **Team**: {issue.team}  **Assignee**: {issue.assignee}")
            if issue.due_date:
                lines.append(f"- **Due**: {issue.due_date}")
            if issue.labels:
                lines.append(f"- **Labels**: {', '.join(issue.labels)}")
            lines.append(f"- **URL**: {issue.url}")
            if issue.description:
                lines.append(f"\n{issue.description[:500]}")
            lines.append("")
        return "\n".join(lines)
