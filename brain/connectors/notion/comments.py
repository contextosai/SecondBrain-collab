"""Notion comment client — read/insert comments, approval polling.

Notion's comment API:
- Can read and insert comments (including replies to existing discussions)
- Cannot start new inline discussion threads
- Cannot edit or delete comments
- Cannot retrieve resolved comments
"""

from __future__ import annotations

import logging
import time
from typing import Any

from brain.connectors.notion.client import NotionRESTClient
from brain.connectors.notion.markdown import _rich_text

logger = logging.getLogger(__name__)

# Marker text that signals an approval in await_approval()
_APPROVAL_MARKERS = ("✅", "approved", "APPROVED", "✓ approved", ":white_check_mark:")


class NotionCommentClient:
    """Read and insert comments on Notion pages.

    Useful for:
    - Human-in-the-loop approval flows
    - Agent writeback notes
    - Reviewer feedback threads
    """

    def __init__(self, client: NotionRESTClient):
        self._client = client

    def list_comments(self, page_id: str) -> list[dict[str, Any]]:
        """Fetch all comments on a page."""
        return self._client.list_comments(page_id)

    def create_comment(self, page_id: str, text: str) -> dict[str, Any]:
        """Insert a plain-text comment on a page.

        Args:
            page_id: The page to comment on.
            text:    Comment text (plain string).

        Returns:
            The created comment object from the Notion API.
        """
        return self._client.create_comment(
            parent={"page_id": page_id},
            rich_text=_rich_text(text),
        )

    def await_approval(
        self,
        page_id: str,
        *,
        timeout_s: float = 300.0,
        poll_interval_s: float = 15.0,
        approval_markers: tuple[str, ...] = _APPROVAL_MARKERS,
    ) -> bool:
        """Poll comments until an approval marker is found or timeout.

        Checks whether any comment text contains one of the
        ``approval_markers`` strings. Returns True on approval, False on
        timeout.

        Args:
            page_id:          Page to watch.
            timeout_s:        Total wait time in seconds.
            poll_interval_s:  Seconds between polls.
            approval_markers: Strings that signal approval.

        Returns:
            True if approval found, False if timeout reached.
        """
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                comments = self.list_comments(page_id)
                for comment in comments:
                    comment_text = _extract_comment_text(comment)
                    if any(marker in comment_text for marker in approval_markers):
                        logger.info("notion: approval detected on page %s", page_id)
                        return True
            except Exception:
                logger.warning("notion: error polling comments on %s", page_id, exc_info=True)
            remaining_s = deadline - time.monotonic()
            if remaining_s <= 0:
                break
            time.sleep(min(poll_interval_s, remaining_s))

        logger.info("notion: approval timeout on page %s after %.0fs", page_id, timeout_s)
        return False

    def get_approval_status(self, page_id: str) -> str:
        """Return "approved", "pending", or "unknown" based on comment content."""
        try:
            comments = self.list_comments(page_id)
        except Exception:
            return "unknown"
        for comment in comments:
            text = _extract_comment_text(comment)
            if any(marker in text for marker in _APPROVAL_MARKERS):
                return "approved"
        return "pending" if comments else "unknown"


def _extract_comment_text(comment: dict[str, Any]) -> str:
    rich_text = comment.get("rich_text") or []
    return "".join(part.get("plain_text", "") for part in rich_text if isinstance(part, dict))
