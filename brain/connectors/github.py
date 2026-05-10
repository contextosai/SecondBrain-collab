"""GitHub connector — incremental sync of issues from GitHub repos."""

from __future__ import annotations

import logging
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from brain.connectors.state import ConnectorStateStore

logger = logging.getLogger(__name__)

CONNECTOR_NAME = "github"

try:
    import httpx
except ImportError:
    httpx = None  # type: ignore[assignment]


@dataclass
class IngestItem:
    """A document ready to feed into the existing ingest pipeline."""

    title: str
    content: str
    source_id: str
    source_url: str
    metadata: dict[str, Any] = field(default_factory=dict)


class GitHubConnector:
    """Sync GitHub issues into the ingest pipeline.

    Uses the GitHub REST API via ``httpx`` (no heavy SDK needed).
    """

    def __init__(
        self,
        token: str | None = None,
        repos: list[str] | None = None,
        state_store: ConnectorStateStore | None = None,
    ):
        self.token = token or os.environ.get("GITHUB_TOKEN", "")
        self.repos = repos or []
        self.state_store = state_store
        self._base_url = "https://api.github.com"

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _get_paginated(
        self, path: str, params: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """Fetch all pages from a GitHub REST API list endpoint via Link header pagination."""
        if httpx is None:
            raise ImportError("GitHub connector requires httpx. Install with: pip install httpx")
        url: str | None = f"{self._base_url}{path}"
        all_items: list[dict[str, Any]] = []
        req_params = dict(params or {})
        while url:
            resp = httpx.get(url, headers=self._headers(), params=req_params, timeout=30)
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, list):
                all_items.extend(data)
            else:
                all_items.append(data)
            # Follow Link: <url>; rel="next" header
            link_header = resp.headers.get("link", "")
            url = None
            req_params = {}  # params are encoded in the next URL already
            for part in link_header.split(","):
                part = part.strip()
                if 'rel="next"' in part:
                    url = part.split(";")[0].strip().strip("<>")
                    break
        return all_items

    def sync(
        self,
        what: set[str] | None = None,
    ) -> list[IngestItem]:
        """Fetch issues for all configured repos.

        Supported *what* values: ``{"issues"}``.
        Wiki and discussions are not supported via the REST API.
        """
        what = what or {"issues"}
        unsupported = what - {"issues"}
        if unsupported:
            logger.warning(
                "GitHub connector: unsupported sync targets %s — only 'issues' is supported",
                unsupported,
            )
        items: list[IngestItem] = []

        for repo in self.repos:
            if "issues" in what:
                items.extend(self._sync_issues(repo))

        logger.info("GitHub sync complete: %d items across %d repos", len(items), len(self.repos))
        return items

    def _sync_issues(self, repo: str) -> list[IngestItem]:
        items: list[IngestItem] = []
        cursor_key = f"{repo}/issues"
        since = None
        if self.state_store:
            since = self.state_store.get_cursor(CONNECTOR_NAME, cursor_key)

        params: dict[str, Any] = {
            "state": "all",
            "sort": "updated",
            "direction": "desc",
            "per_page": 100,
        }
        if since:
            params["since"] = since

        newest_ts: str | None = None
        try:
            issues = self._get_paginated(f"/repos/{repo}/issues", params)
        except Exception:
            logger.error("Failed to fetch issues for %s", repo, exc_info=True)
            return items

        for issue in issues:
            if issue.get("pull_request"):
                continue

            updated = issue.get("updated_at", "")
            if newest_ts is None:
                newest_ts = updated

            number = issue.get("number", 0)
            title = issue.get("title", "")
            body = issue.get("body", "") or ""
            labels = [lbl.get("name", "") for lbl in issue.get("labels", [])]
            url = issue.get("html_url", "")

            content = f"# {title}\n\n"
            if labels:
                content += f"Labels: {', '.join(labels)}\n\n"
            content += body

            items.append(
                IngestItem(
                    title=f"[{repo}] #{number}: {title}",
                    content=content,
                    source_id=f"github:{repo}/issues/{number}",
                    source_url=url,
                    metadata={
                        "connector": CONNECTOR_NAME,
                        "repo": repo,
                        "issue_number": number,
                        "labels": labels,
                        "state": issue.get("state", ""),
                        "updated_at": updated,
                    },
                )
            )

        if newest_ts and self.state_store:
            self.state_store.set_cursor(
                CONNECTOR_NAME, cursor_key, newest_ts, {"synced_count": len(items)}
            )

        return items

    def write_items_to_vault(self, items: list[IngestItem], vault_path: Path) -> list[Path]:
        """Write IngestItems as Markdown files into the vault for ingest."""
        output_dir = vault_path / "00_inbox" / "github"
        output_dir.mkdir(parents=True, exist_ok=True)
        paths: list[Path] = []

        for item in items:
            safe_name = "".join(c if c.isalnum() or c in " -_" else "_" for c in item.title)
            safe_name = safe_name.strip()[:80] or item.source_id.replace(":", "_")
            # Append short UUID suffix to prevent filename collisions
            uid = uuid.uuid4().hex[:8]
            out_path = output_dir / f"{safe_name}_{uid}.md"

            fm_data = {
                "title": item.title,
                "source": item.source_url,
                "connector": CONNECTOR_NAME,
                "synced_at": datetime.now(timezone.utc).isoformat(),
            }
            frontmatter = (
                f"---\n{yaml.dump(fm_data, allow_unicode=True, default_flow_style=False)}---\n\n"
            )
            out_path.write_text(frontmatter + item.content, encoding="utf-8")
            paths.append(out_path)

        return paths
