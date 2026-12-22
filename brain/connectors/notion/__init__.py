"""Notion connector package — incremental sync + bidirectional writeback.

Re-exports the legacy public API for full backward compatibility:

    from brain.connectors.notion import (
        IngestItem,           # unchanged dataclass
        NotionConnector,      # shim over NotionSyncEngine
        _blocks_to_markdown,  # relocated to markdown.py
        _page_title,          # preserved with original fallback-to-ID behavior
    )

New code should import directly from the submodules:

    from brain.connectors.notion.sync import NotionSyncEngine
    from brain.connectors.notion.client import NotionRESTClient
    from brain.connectors.notion.markdown import blocks_to_markdown, markdown_to_blocks
    from brain.connectors.notion.store import NotionSyncStore
    from brain.connectors.notion.policy import NotionSyncPolicy
    from brain.connectors.notion.projector import NotionProjector
    from brain.connectors.notion.comments import NotionCommentClient
    from brain.connectors.notion.files import NotionFileClient
    from brain.connectors.notion.webhook_server import NotionWebhookServer
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from brain.connectors.notion.auth import NotionAuth
from brain.connectors.notion.client import NotionRESTClient
from brain.connectors.notion.comments import NotionCommentClient
from brain.connectors.notion.files import NotionFileClient
from brain.connectors.notion.markdown import blocks_to_markdown
from brain.connectors.notion.models import IngestItem
from brain.connectors.notion.policy import NotionSyncPolicy
from brain.connectors.notion.projector import NotionProjector
from brain.connectors.notion.store import NotionSyncStore
from brain.connectors.notion.sync import CONNECTOR_NAME, NotionSyncEngine
from brain.connectors.notion.webhook_server import NotionWebhookServer
from brain.connectors.state import ConnectorStateStore

logger = logging.getLogger(__name__)


# ── Backward-compat: _blocks_to_markdown ─────────────────────────────────────
# Re-exported under the private name used by tests and existing callers.

_blocks_to_markdown = blocks_to_markdown


# ── Backward-compat: _page_title ─────────────────────────────────────────────
# Preserves the ORIGINAL behavior: falls back to page["id"], not empty string.
# (mapper.extract_page_title() returns "" on miss — different semantics.)


def _page_title(page: dict[str, Any]) -> str:
    """Extract title from a Notion page object.

    Returns the page ID as fallback (original behavior preserved for compat).
    New code should use mapper.extract_page_title() instead.
    """
    props = page.get("properties", {})
    for prop in props.values():
        if prop.get("type") == "title":
            parts = prop.get("title", [])
            return "".join(p.get("plain_text", "") for p in parts)
    return page.get("id", "Untitled")


# ── Backward-compat: NotionConnector ─────────────────────────────────────────
# Thin shim that preserves the old __init__(token, root_page_ids, state_store)
# signature and delegates to NotionSyncEngine for all real work.


class NotionConnector:
    """Backward-compatible connector shim.

    Preserves the legacy interface:
      - __init__(token, root_page_ids, state_store)
      - sync() → list[IngestItem]
      - write_items_to_vault(items, vault_path) → list[Path]
      - _ensure_client() → notion-client SDK Client (for callers that use it directly)

    New code should use NotionSyncEngine directly.
    """

    def __init__(
        self,
        token: str,
        root_page_ids: list[str] | None = None,
        state_store: ConnectorStateStore | None = None,
    ):
        self.token = token
        self.root_page_ids = root_page_ids or []
        self.state_store = state_store
        self._client = None

    def _ensure_client(self) -> Any:
        """Return a notion-client SDK Client (lazy-initialised).

        Kept for backward compat with callers that access the SDK client
        directly. New code uses NotionRESTClient instead.
        """
        if self._client is None:
            try:
                from notion_client import Client  # type: ignore[import]
            except ImportError as exc:
                raise ImportError(
                    "Notion connector requires notion-client. "
                    "Install with: pip install 'secondbrain-os[connectors]'"
                ) from exc
            self._client = Client(auth=self.token)
        return self._client

    def sync(self) -> list[IngestItem]:
        """Fetch pages (incrementally) and return IngestItems.

        Delegates to NotionSyncEngine.pull_index().
        """
        engine = NotionSyncEngine(
            NotionAuth(token=self.token),
            root_page_ids=self.root_page_ids,
            state_store=self.state_store,
        )
        return engine.pull_index()

    def write_items_to_vault(self, items: list[IngestItem], vault_path: Path) -> list[Path]:
        """Write IngestItems to the vault as Markdown files.

        Delegates to NotionSyncEngine.write_items_to_vault().
        Body-for-body identical to the original implementation.
        Does not require authentication (no Notion API calls made).
        """
        engine = NotionSyncEngine(NotionAuth(token=""))
        return engine.write_items_to_vault(items, vault_path)


__all__ = [
    # Backward-compat names
    "IngestItem",
    "NotionConnector",
    "_blocks_to_markdown",
    "_page_title",
    # New public API
    "NotionAuth",
    "NotionRESTClient",
    "NotionSyncEngine",
    "NotionSyncStore",
    "NotionSyncPolicy",
    "NotionProjector",
    "NotionCommentClient",
    "NotionFileClient",
    "NotionWebhookServer",
    "CONNECTOR_NAME",
]
