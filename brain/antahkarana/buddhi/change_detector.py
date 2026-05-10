"""Buddhi — change detection between context snapshots."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ChangeReport:
    """Diff between two context snapshots."""

    added: list[dict[str, Any]] = field(default_factory=list)
    removed: list[dict[str, Any]] = field(default_factory=list)
    modified: list[dict[str, Any]] = field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        return bool(self.added or self.removed or self.modified)

    @property
    def change_count(self) -> int:
        return len(self.added) + len(self.removed) + len(self.modified)


class ChangeDetector:
    """Diff two context snapshots by item id/source to find adds/removes/modifies."""

    @staticmethod
    def _item_key(item: dict[str, Any]) -> str:
        return item.get("id") or item.get("source") or item.get("content", "")[:60]

    def diff(
        self,
        old_items: list[dict[str, Any]],
        new_items: list[dict[str, Any]],
    ) -> ChangeReport:
        old_map = {self._item_key(i): i for i in old_items}
        new_map = {self._item_key(i): i for i in new_items}
        old_keys = set(old_map)
        new_keys = set(new_map)

        added = [new_map[k] for k in sorted(new_keys - old_keys)]
        removed = [old_map[k] for k in sorted(old_keys - new_keys)]
        modified = []
        for k in sorted(old_keys & new_keys):
            if old_map[k].get("content") != new_map[k].get("content"):
                modified.append(new_map[k])

        return ChangeReport(added=added, removed=removed, modified=modified)
