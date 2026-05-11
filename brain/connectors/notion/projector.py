"""Notion projector — publish SecondBrain artifacts to Notion pages.

Converts local markdown artifacts (decisions, summaries, task lists) into
Notion pages, with create and update operations.
"""

from __future__ import annotations

import logging
from typing import Any

from brain.connectors.notion.client import NotionRESTClient
from brain.connectors.notion.markdown import _rich_text, markdown_to_blocks
from brain.connectors.notion.policy import NotionSyncPolicy

logger = logging.getLogger(__name__)


class NotionProjector:
    """Projects SecondBrain artifacts (decisions, docs, tasks) to Notion.

    All write operations require ``policy.write_enabled = True``.
    """

    def __init__(self, client: NotionRESTClient, policy: NotionSyncPolicy):
        self._client = client
        self._policy = policy

    def create(
        self,
        parent_id: str,
        title: str,
        content_md: str,
        *,
        parent_type: str = "page_id",
        extra_properties: dict[str, Any] | None = None,
    ) -> str:
        """Create a new Notion page containing the given markdown content.

        Args:
            parent_id:        ID of the parent page or database.
            title:            Page title.
            content_md:       Markdown content to render as blocks.
            parent_type:      "page_id" or "database_id".
            extra_properties: Additional page properties (for database rows).

        Returns:
            The new page's ID.
        """
        self._policy.assert_write_enabled()

        properties: dict[str, Any] = {
            "title": {"title": _rich_text(title)},
        }
        if extra_properties:
            properties.update(extra_properties)

        children = markdown_to_blocks(content_md) if content_md.strip() else []

        result = self._client.create_page(
            parent={parent_type: parent_id},
            properties=properties,
            children=children or None,
        )
        page_id = str(result.get("id", ""))
        logger.info("notion: created page %r (id=%s)", title, page_id)
        return page_id

    def update(self, page_id: str, content_md: str) -> None:
        """Append new content blocks to an existing Notion page.

        Note: Notion's API does not support replacing existing blocks in
        bulk. This method appends new blocks. For a full replace, the
        caller should archive the old page and create a new one.

        Args:
            page_id:    Target page ID.
            content_md: Markdown content to append as blocks.
        """
        self._policy.assert_write_enabled()
        blocks = markdown_to_blocks(content_md)
        if not blocks:
            logger.warning("notion: update called with empty content for page %s", page_id)
            return
        self._client.append_block_children(page_id, blocks)
        logger.info("notion: appended %d blocks to page %s", len(blocks), page_id)

    def update_properties(self, page_id: str, properties: dict[str, Any]) -> None:
        """Update page properties (e.g. status, tags, due date)."""
        self._policy.assert_write_enabled()
        self._client.update_page_properties(page_id, properties)
        logger.info("notion: updated properties on page %s", page_id)
