"""Obsidian vault connector — read and index a local Obsidian vault.

Obsidian stores notes as plain markdown files in a local folder.
This connector discovers those files and feeds them into the ingest pipeline.

Usage::

    connector = ObsidianConnector(vault_path=Path("~/Documents/MyVault").expanduser())
    files = connector.list_notes()
    summary = connector.ingest_all(ingest_service, options)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

CONNECTOR_NAME = "obsidian"

# Files/directories to always skip
_SKIP_DIRS = {".obsidian", ".trash", ".git", "node_modules"}
_SUPPORTED_EXTS = {".md", ".canvas"}


@dataclass
class ObsidianNote:
    """Metadata for a single Obsidian note."""

    path: Path
    title: str
    relative_path: str
    modified_at: datetime
    size_bytes: int
    tags: list[str]


class ObsidianConnector:
    """Read and index a local Obsidian vault."""

    def __init__(
        self,
        vault_path: Path | str,
        skip_dirs: set[str] | None = None,
        supported_exts: set[str] | None = None,
    ) -> None:
        self._vault_path = Path(vault_path).expanduser().resolve()
        self._skip_dirs = skip_dirs or _SKIP_DIRS
        self._supported_exts = supported_exts or _SUPPORTED_EXTS

    @classmethod
    def from_settings(cls, settings: Any) -> "ObsidianConnector":
        vault_path = Path(settings.vault_path).expanduser()
        return cls(
            vault_path=vault_path,
            skip_dirs=set(settings.skip_dirs) if settings.skip_dirs else None,
        )

    def is_available(self) -> bool:
        """Check if the vault directory exists."""
        return self._vault_path.exists() and self._vault_path.is_dir()

    def list_notes(self, max_notes: int | None = None) -> list[ObsidianNote]:
        """Return all markdown notes in the vault, sorted by modification time."""
        if not self.is_available():
            logger.warning("Obsidian vault not found: %s", self._vault_path)
            return []

        notes = []
        for path in self._vault_path.rglob("*"):
            if not path.is_file():
                continue
            # Skip hidden/system directories
            if any(part in self._skip_dirs for part in path.relative_to(self._vault_path).parts):
                continue
            if path.suffix.lower() not in self._supported_exts:
                continue

            try:
                stat = path.stat()
                tags = self._extract_tags(path)
                notes.append(
                    ObsidianNote(
                        path=path,
                        title=path.stem,
                        relative_path=str(path.relative_to(self._vault_path)),
                        modified_at=datetime.fromtimestamp(stat.st_mtime),
                        size_bytes=stat.st_size,
                        tags=tags,
                    )
                )
            except OSError:
                continue

        notes.sort(key=lambda n: n.modified_at, reverse=True)
        return notes[:max_notes] if max_notes else notes

    def _extract_tags(self, path: Path) -> list[str]:
        """Extract #tags from a markdown file (first 100 lines only)."""
        tags: list[str] = []
        try:
            with path.open(encoding="utf-8", errors="replace") as f:
                for i, line in enumerate(f):
                    if i > 100:
                        break
                    for word in line.split():
                        if word.startswith("#") and len(word) > 1 and word[1].isalpha():
                            tags.append(word.lstrip("#").lower())
        except OSError:
            pass
        return list(dict.fromkeys(tags))  # dedupe, preserve order

    def summary(self) -> dict[str, Any]:
        """Return a summary of the vault for display."""
        if not self.is_available():
            return {"available": False, "vault_path": str(self._vault_path)}

        notes = self.list_notes()
        total_size = sum(n.size_bytes for n in notes)
        all_tags: dict[str, int] = {}
        for n in notes:
            for t in n.tags:
                all_tags[t] = all_tags.get(t, 0) + 1
        top_tags = sorted(all_tags.items(), key=lambda x: -x[1])[:10]

        return {
            "available": True,
            "vault_path": str(self._vault_path),
            "note_count": len(notes),
            "total_size_kb": round(total_size / 1024, 1),
            "top_tags": [{"tag": t, "count": c} for t, c in top_tags],
            "newest_note": notes[0].relative_path if notes else None,
        }

    def ingest_all(
        self,
        ingest_service: Any,
        ingest_options: Any,
        *,
        modified_since: datetime | None = None,
    ) -> Any:
        """Run the ingest pipeline on the vault directory.

        Optionally filter to notes modified since a given datetime.
        Returns an IngestSummary.
        """
        if not self.is_available():
            raise FileNotFoundError(f"Obsidian vault not found: {self._vault_path}")

        if modified_since:
            # Filter to recently modified notes and ingest each individually
            notes = [n for n in self.list_notes() if n.modified_at >= modified_since]
            logger.info(
                "Obsidian incremental ingest: %d notes modified since %s",
                len(notes),
                modified_since,
            )
            from brain.ingest import IngestSummary

            combined = IngestSummary()
            for note in notes:
                s = ingest_service.ingest_path(note.path, ingest_options)
                combined.indexed_count += s.indexed_count
                combined.skipped_count += s.skipped_count
                combined.error_count += s.error_count
                combined.total_chunks += s.total_chunks
            return combined

        return ingest_service.ingest_path(self._vault_path, ingest_options)
