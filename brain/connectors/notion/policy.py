"""Notion sync policy: conflict resolution, page filtering, write guards."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class ConflictResolution(str, Enum):
    LOCAL_WINS = "local-wins"
    NOTION_WINS = "notion-wins"
    MERGE = "merge"
    MANUAL = "manual"


@dataclass
class NotionSyncPolicy:
    """Controls conflict handling, page allow/block lists, and write safety.

    Defaults are read-safe:
    - NOTION_WINS conflict resolution
    - No page filtering (all accessible pages allowed)
    - write_enabled=False (any push/writeback call raises PermissionError)
    """

    conflict_resolution: ConflictResolution = ConflictResolution.NOTION_WINS
    """How to handle content conflicts between local vault and Notion."""

    allow_page_ids: list[str] = field(default_factory=list)
    """If non-empty, only these page IDs are synced. Empty = all allowed."""

    block_page_ids: list[str] = field(default_factory=list)
    """These page IDs are always excluded, even if in allow_page_ids."""

    allow_database_ids: list[str] = field(default_factory=list)
    """If non-empty, only these database IDs are queried. Empty = all allowed."""

    max_pages_per_sync: int = 500
    """Hard cap on pages processed in a single sync run."""

    write_enabled: bool = False
    """Guard for push/writeback operations. Must be set True explicitly."""

    def is_page_allowed(self, page_id: str) -> bool:
        """Return True if this page should be synced under the current policy."""
        if page_id in self.block_page_ids:
            return False
        if self.allow_page_ids:
            return page_id in self.allow_page_ids
        return True

    def assert_write_enabled(self) -> None:
        """Raise PermissionError if write operations are not enabled."""
        if not self.write_enabled:
            raise PermissionError(
                "Notion write operations are disabled by policy. "
                "Set write_enabled=True to enable push/writeback."
            )

    def resolve_conflict(self, *, local: dict[str, Any], remote: dict[str, Any]) -> dict[str, Any]:
        """Return the version to use given a detected conflict.

        Args:
            local:  Local vault representation of the content.
            remote: Notion API representation of the content.

        Returns:
            The winning version dict.

        Raises:
            NotImplementedError: For MERGE (not yet implemented).
            ValueError: For MANUAL (human intervention required).
        """
        if self.conflict_resolution == ConflictResolution.LOCAL_WINS:
            return local
        if self.conflict_resolution == ConflictResolution.NOTION_WINS:
            return remote
        if self.conflict_resolution == ConflictResolution.MERGE:
            raise NotImplementedError(
                "Merge conflict resolution is not yet implemented. "
                "Use LOCAL_WINS or NOTION_WINS for automatic resolution."
            )
        raise ValueError(
            "MANUAL conflict resolution requires human intervention. "
            "Inspect the conflict and choose a resolution explicitly."
        )
