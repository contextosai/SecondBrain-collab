"""Manage vault/wiki/index.md (page catalog) and vault/wiki/log.md (append-only log)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import WikiPage


_LOG_HEADER = "# Wiki Log\n\nAppend-only record of all wiki operations.\n\n"
_INDEX_HEADER = """\
# Wiki Index

> Auto-maintained by `sb wiki`. Do not edit manually.

"""


class WikiIndex:
    """Maintains index.md (catalog) and log.md (operation log) in the wiki root."""

    def __init__(self, wiki_dir: Path) -> None:
        self.wiki_dir = wiki_dir
        self.wiki_dir.mkdir(parents=True, exist_ok=True)
        self.index_path = wiki_dir / "index.md"
        self.log_path = wiki_dir / "log.md"

    # ------------------------------------------------------------------
    # index.md — page catalog
    # ------------------------------------------------------------------

    def rebuild(self, pages: list["WikiPage"]) -> None:
        """Rebuild index.md from the full list of pages."""
        sections: dict[str, list[str]] = {
            "entity": [],
            "concept": [],
            "source": [],
            "synthesis": [],
            "answer": [],
        }
        for page in sorted(pages, key=lambda p: p.title.lower()):
            # Extract first non-empty, non-heading line as summary
            summary = ""
            for line in page.body.splitlines():
                line = line.strip().lstrip("#").strip()
                if line and not line.startswith("---"):
                    summary = line[:120]
                    break
            updated = page.updated_at.strftime("%Y-%m-%d")
            pt = page.page_type.value
            rel_path = f"{_subdir(pt)}/{page.slug}.md"
            flags: list[str] = [f"confidence {page.effective_confidence():.2f}", page.tier]
            if page.is_stale():
                flags.append("stale")
            if page.is_superseded():
                flags.append("superseded")
            sections[pt].append(
                f"- [{page.title}]({rel_path}) — {summary} "
                f"*(updated {updated}; {'; '.join(flags)})*"
            )

        lines = [_INDEX_HEADER]
        label = {
            "entity": "## Entities",
            "concept": "## Concepts",
            "source": "## Sources",
            "synthesis": "## Synthesis",
            "answer": "## Filed Answers",
        }
        for pt, header in label.items():
            entries = sections[pt]
            if entries:
                lines.append(header + "\n")
                lines.extend(entries)
                lines.append("")

        lines.append(
            f"\n---\n*{len(pages)} total pages — last rebuilt {datetime.now(tz=timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}*\n"  # noqa: E501
        )
        self.index_path.write_text("\n".join(lines), encoding="utf-8")

    def read_index(self) -> str:
        """Return the full text of index.md, or empty string if it doesn't exist."""
        if not self.index_path.exists():
            return ""
        return self.index_path.read_text(encoding="utf-8")

    # ------------------------------------------------------------------
    # log.md — append-only operation log
    # ------------------------------------------------------------------

    def append_log(
        self,
        operation: str,
        detail: str,
        extra_lines: list[str] | None = None,
    ) -> None:
        """Append one entry to log.md.

        Format: ``## [YYYY-MM-DD] <operation> | <detail>``
        """
        today = datetime.now(tz=timezone.utc).strftime("%Y-%m-%d")
        entry = f"\n## [{today}] {operation} | {detail}\n"
        if extra_lines:
            entry += "\n" + "\n".join(extra_lines) + "\n"

        if not self.log_path.exists():
            self.log_path.write_text(_LOG_HEADER + entry, encoding="utf-8")
        else:
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(entry)


def _subdir(page_type: str) -> str:
    mapping = {
        "entity": "entities",
        "concept": "concepts",
        "source": "sources",
        "synthesis": "synthesis",
        "answer": "answers",
    }
    return mapping.get(page_type, page_type)
