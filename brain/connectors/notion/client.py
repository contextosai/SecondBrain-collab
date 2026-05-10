"""Notion REST client — rate-limited, data-source-aware, httpx-based.

Uses the Notion API (version 2022-06-28) directly via httpx rather than
the notion-client SDK, so it works in environments where the SDK is not
installed and gives us full control over retries and rate limiting.

Rate limit: 3 requests per second per integration (429 / Retry-After).
"""

from __future__ import annotations

import logging
import time
from typing import Any

from brain.connectors.notion.auth import NotionAuth

logger = logging.getLogger(__name__)

_API_BASE = "https://api.notion.com/v1"
_NOTION_VERSION = "2022-06-28"
_RATE_LIMIT_RPS = 3
_RETRY_BUDGET = 3
_RETRY_DELAYS = (1.0, 2.0, 4.0)


class NotionRESTClient:
    """Low-level Notion REST client.

    All methods raise on unrecoverable HTTP errors. Callers should catch
    exceptions for graceful degradation.
    """

    def __init__(self, auth: NotionAuth, *, timeout: float = 30.0):
        self._auth = auth
        self._timeout = timeout
        self._last_request_time: float = 0.0

    # ── Rate limiting ─────────────────────────────────────────────────────────

    def _throttle(self) -> None:
        min_gap = 1.0 / _RATE_LIMIT_RPS
        elapsed = time.monotonic() - self._last_request_time
        if elapsed < min_gap:
            time.sleep(min_gap - elapsed)
        self._last_request_time = time.monotonic()

    # ── Core HTTP ─────────────────────────────────────────────────────────────

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute one request with retry on 429, respecting Retry-After."""
        try:
            import httpx
        except ImportError as exc:
            raise ImportError(
                "Notion REST client requires httpx. Install with: pip install httpx"
            ) from exc

        url = f"{_API_BASE}{path}"
        headers = {
            "Authorization": f"Bearer {self._auth.token}",
            "Notion-Version": _NOTION_VERSION,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        last_exc: Exception | None = None
        for attempt, delay in enumerate(_RETRY_DELAYS):
            self._throttle()
            try:
                resp = httpx.request(
                    method,
                    url,
                    headers=headers,
                    json=json,
                    params=params,
                    timeout=self._timeout,
                )
            except httpx.RequestError as exc:
                logger.warning("notion: request error %s %s: %s", method, path, exc)
                last_exc = exc
                time.sleep(delay)
                continue

            if resp.status_code == 429:
                retry_after = float(resp.headers.get("Retry-After", str(delay)))
                logger.warning(
                    "notion: rate limited (attempt %d), sleeping %.1fs",
                    attempt + 1,
                    retry_after,
                )
                time.sleep(retry_after)
                continue

            resp.raise_for_status()
            return resp.json()

        if last_exc:
            raise last_exc
        raise RuntimeError(f"notion: exhausted retries for {method} {path}")

    # ── Search ────────────────────────────────────────────────────────────────

    def search(
        self,
        *,
        query: str = "",
        filter: dict[str, Any] | None = None,
        sort: dict[str, Any] | None = None,
        page_size: int = 100,
        start_cursor: str | None = None,
    ) -> dict[str, Any]:
        """Search pages and databases the integration has access to."""
        body: dict[str, Any] = {"page_size": min(page_size, 100)}
        if query:
            body["query"] = query
        if filter:
            body["filter"] = filter
        if sort:
            body["sort"] = sort
        if start_cursor:
            body["start_cursor"] = start_cursor
        return self._request("POST", "/search", json=body)

    def search_all_pages(
        self,
        *,
        sort_by: str = "last_edited_time",
        direction: str = "descending",
        start_cursor: str | None = None,
    ) -> dict[str, Any]:
        """Convenience: search for pages sorted by last_edited_time."""
        return self.search(
            filter={"value": "page", "property": "object"},
            sort={"direction": direction, "timestamp": sort_by},
            page_size=100,
            start_cursor=start_cursor,
        )

    # ── Page operations ───────────────────────────────────────────────────────

    def get_page(self, page_id: str) -> dict[str, Any]:
        """Retrieve a page by ID."""
        return self._request("GET", f"/pages/{page_id}")

    def update_page_properties(self, page_id: str, properties: dict[str, Any]) -> dict[str, Any]:
        """Update page properties."""
        return self._request("PATCH", f"/pages/{page_id}", json={"properties": properties})

    def create_page(
        self,
        parent: dict[str, Any],
        properties: dict[str, Any],
        children: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Create a new page."""
        body: dict[str, Any] = {"parent": parent, "properties": properties}
        if children:
            body["children"] = children
        return self._request("POST", "/pages", json=body)

    def archive_page(self, page_id: str) -> dict[str, Any]:
        """Archive (soft-delete) a page."""
        return self._request("PATCH", f"/pages/{page_id}", json={"archived": True})

    def move_page(self, page_id: str, parent_id: str) -> dict[str, Any]:
        """Move a page to a new parent."""
        return self._request(
            "PATCH",
            f"/pages/{page_id}",
            json={"parent": {"type": "page_id", "page_id": parent_id}},
        )

    # ── Block operations ──────────────────────────────────────────────────────

    def get_block_children(self, block_id: str, *, page_size: int = 100) -> list[dict[str, Any]]:
        """Fetch all direct block children, following Notion pagination cursors."""
        blocks: list[dict[str, Any]] = []
        start_cursor: str | None = None
        while True:
            params: dict[str, Any] = {"page_size": min(page_size, 100)}
            if start_cursor:
                params["start_cursor"] = start_cursor
            response = self._request("GET", f"/blocks/{block_id}/children", params=params)
            blocks.extend(response.get("results", []))
            if not response.get("has_more"):
                break
            start_cursor = response.get("next_cursor")
        return blocks

    def append_block_children(
        self, block_id: str, children: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Append new blocks to a page or block."""
        return self._request(
            "PATCH",
            f"/blocks/{block_id}/children",
            json={"children": children},
        )

    def get_block(self, block_id: str) -> dict[str, Any]:
        """Retrieve a single block."""
        return self._request("GET", f"/blocks/{block_id}")

    def update_block(self, block_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """Update a block's content."""
        return self._request("PATCH", f"/blocks/{block_id}", json=body)

    def delete_block(self, block_id: str) -> dict[str, Any]:
        """Delete (archive) a block."""
        return self._request("DELETE", f"/blocks/{block_id}")

    # ── Data source / database operations ────────────────────────────────────

    def query_data_source(
        self,
        data_source_id: str,
        *,
        filter: dict[str, Any] | None = None,
        sorts: list[dict[str, Any]] | None = None,
        page_size: int = 100,
        start_cursor: str | None = None,
    ) -> dict[str, Any]:
        """Query a data source (Notion 2025-09-03 model)."""
        body: dict[str, Any] = {
            "data_source_id": data_source_id,
            "page_size": min(max(page_size, 1), 100),
        }
        if filter:
            body["filter"] = filter
        if sorts:
            body["sorts"] = sorts
        if start_cursor:
            body["start_cursor"] = start_cursor
        return self._request("POST", "/databases/query", json=body)

    def get_database(self, database_id: str) -> dict[str, Any]:
        """Retrieve database metadata (includes data_source_id mapping)."""
        return self._request("GET", f"/databases/{database_id}")

    def get_data_source(self, data_source_id: str) -> dict[str, Any]:
        """Retrieve data source schema."""
        return self._request("GET", f"/databases/{data_source_id}")

    # ── Comments ─────────────────────────────────────────────────────────────

    def list_comments(self, block_id: str, *, page_size: int = 100) -> list[dict[str, Any]]:
        """List all comments on a page or block."""
        comments: list[dict[str, Any]] = []
        start_cursor: str | None = None
        while True:
            params: dict[str, Any] = {
                "block_id": block_id,
                "page_size": min(page_size, 100),
            }
            if start_cursor:
                params["start_cursor"] = start_cursor
            response = self._request("GET", "/comments", params=params)
            comments.extend(response.get("results", []))
            if not response.get("has_more"):
                break
            start_cursor = response.get("next_cursor")
        return comments

    def create_comment(
        self, parent: dict[str, Any], rich_text: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Insert a comment."""
        return self._request("POST", "/comments", json={"parent": parent, "rich_text": rich_text})

    # ── Files ─────────────────────────────────────────────────────────────────

    def download_file(self, file_url: str) -> bytes:
        """Download a file from a Notion-hosted URL."""
        try:
            import httpx
        except ImportError as exc:
            raise ImportError("httpx required for file downloads") from exc
        resp = httpx.get(file_url, timeout=self._timeout, follow_redirects=True)
        resp.raise_for_status()
        return resp.content

    # ── Users ─────────────────────────────────────────────────────────────────

    def list_users(self, *, page_size: int = 100) -> list[dict[str, Any]]:
        """List all users in the workspace."""
        users: list[dict[str, Any]] = []
        start_cursor: str | None = None
        while True:
            params: dict[str, Any] = {"page_size": min(page_size, 100)}
            if start_cursor:
                params["start_cursor"] = start_cursor
            response = self._request("GET", "/users", params=params)
            users.extend(response.get("results", []))
            if not response.get("has_more"):
                break
            start_cursor = response.get("next_cursor")
        return users

    def get_user(self, user_id: str) -> dict[str, Any]:
        """Retrieve a user by ID."""
        return self._request("GET", f"/users/{user_id}")
