"""Progressive-disclosure index for the docs/ tree.

The harness article's lesson on docs: don't dump every file into the agent's
context — give it a one-screen index of what exists, and let it lazy-load the
specific document it needs. ``docs/pages-index.md`` is that index.

Pure stdlib: walks a docs root, extracts a one-line summary from each markdown
file (first H1 if present, otherwise first non-empty paragraph), groups by
top-level subdirectory, and renders a pages-index.md the agent can ingest at the
start of a session.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence


_DEFAULT_EXCLUDE_DIRS: tuple[str, ...] = ("archive",)
_INDEX_FILE_NAME = "pages-index.md"
_MAX_SUMMARY_CHARS = 140


@dataclass
class DocEntry:
    """Single markdown file: relative path + extracted one-line summary."""

    path: str  # path relative to docs_root, e.g. "guides/chat.md"
    title: str  # extracted H1 (or filename stem if no H1)
    summary: str  # first paragraph after the H1, trimmed to one line

    def to_dict(self) -> dict[str, str]:
        return {"path": self.path, "title": self.title, "summary": self.summary}


@dataclass
class DocSection:
    """Top-level subdirectory under docs/, e.g. "guides", or "" for root files."""

    name: str
    entries: list[DocEntry] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {"name": self.name, "entries": [e.to_dict() for e in self.entries]}


@dataclass
class DocsIndex:
    """Composed docs index: header + ordered sections."""

    docs_root: str
    generated_at: str
    file_count: int
    sections: list[DocSection]
    excluded_dirs: list[str]

    def to_dict(self) -> dict[str, object]:
        return {
            "docs_root": self.docs_root,
            "generated_at": self.generated_at,
            "file_count": self.file_count,
            "excluded_dirs": list(self.excluded_dirs),
            "sections": [s.to_dict() for s in self.sections],
        }

    def to_markdown(self) -> str:
        docs_root_label = Path(self.docs_root).name or self.docs_root
        lines: list[str] = [
            "# Documentation Index",
            "",
            "_Auto-generated; do not hand-edit. Regenerate with `sb codebase docs-index --write`._",
            "",
            f"_Generated {self.generated_at} from `{docs_root_label}` "
            f"({self.file_count} markdown files indexed"
            + (f"; excluded subdirs: {', '.join(self.excluded_dirs)}" if self.excluded_dirs else "")
            + ")._",
            "",
            "Use this as a routing table — read the linked file directly when you "
            "need the detail. Don't try to hold every doc in working memory.",
            "",
        ]
        for section in self.sections:
            heading = section.name if section.name else "(repo root)"
            lines.append(f"## `{heading}/`" if section.name else "## (top-level)")
            lines.append("")
            for entry in section.entries:
                summary = entry.summary or "(no summary extracted)"
                lines.append(f"- [`{entry.path}`]({entry.path}) — **{entry.title}** — {summary}")
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"


def build_docs_index(
    docs_root: Path,
    *,
    exclude_dirs: Sequence[str] = _DEFAULT_EXCLUDE_DIRS,
    include_index_file: bool = False,
) -> DocsIndex:
    """Walk *docs_root* and assemble a DocsIndex.

    Args:
        docs_root: directory to scan for markdown files.
        exclude_dirs: top-level subdir names to skip entirely (e.g. archive/).
        include_index_file: if False (default), the pages-index.md file itself is
            skipped to avoid circular self-reference on regeneration.
    """
    docs_root = Path(docs_root).resolve()
    excluded = list(exclude_dirs)
    sections_by_name: dict[str, DocSection] = {}

    for md in sorted(docs_root.rglob("*.md")):
        rel = md.relative_to(docs_root)
        parts = rel.parts
        if not include_index_file and rel.name == _INDEX_FILE_NAME and len(parts) == 1:
            continue
        top = parts[0] if len(parts) > 1 else ""
        if top and top in excluded:
            continue

        try:
            text = md.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            text = ""
        title, summary = _extract_title_and_summary(text, fallback_title=md.stem)
        section = sections_by_name.setdefault(top, DocSection(name=top))
        section.entries.append(
            DocEntry(path=str(rel).replace("\\", "/"), title=title, summary=summary)
        )

    # Stable section ordering: empty (top-level) first, then alphabetical.
    ordered: list[DocSection] = []
    if "" in sections_by_name:
        ordered.append(sections_by_name.pop(""))
    for name in sorted(sections_by_name):
        ordered.append(sections_by_name[name])

    file_count = sum(len(s.entries) for s in ordered)
    return DocsIndex(
        docs_root=str(docs_root),
        generated_at=datetime.now(timezone.utc).isoformat(),
        file_count=file_count,
        sections=ordered,
        excluded_dirs=excluded,
    )


def write_docs_index(
    docs_root: Path,
    *,
    exclude_dirs: Sequence[str] = _DEFAULT_EXCLUDE_DIRS,
) -> Path:
    """Build the index and write it to ``<docs_root>/pages-index.md``. Returns the path."""
    index = build_docs_index(docs_root, exclude_dirs=exclude_dirs)
    out = Path(docs_root).resolve() / _INDEX_FILE_NAME
    out.write_text(index.to_markdown(), encoding="utf-8")
    return out


# ---------------------------------------------------------------------------
# Markdown extraction (deliberately minimal — no external parser needed)
# ---------------------------------------------------------------------------


def _extract_title_and_summary(text: str, *, fallback_title: str) -> tuple[str, str]:
    """Extract a one-line title (first H1) and one-line summary (first paragraph).

    Skips YAML frontmatter, code fences, and HTML comments before scanning.
    """
    lines = text.splitlines()

    # Strip YAML frontmatter ('---' fence at top).
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                lines = lines[i + 1 :]
                break

    title = ""
    in_code = False
    cursor = 0
    for i, raw in enumerate(lines):
        stripped = raw.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        if stripped.startswith("# "):
            title = stripped.lstrip("# ").strip()
            cursor = i + 1
            break

    if not title:
        title = fallback_title.replace("_", " ").replace("-", " ").strip().title() or "Untitled"

    summary_chunks: list[str] = []
    in_code = False
    for raw in lines[cursor:]:
        stripped = raw.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        if not stripped:
            if summary_chunks:
                break
            continue
        if stripped.startswith("#"):
            # Hit the next heading without a paragraph — stop.
            if summary_chunks:
                break
            continue
        if stripped.startswith("<!--"):
            continue
        summary_chunks.append(stripped)

    summary = " ".join(summary_chunks)
    if len(summary) > _MAX_SUMMARY_CHARS:
        summary = summary[: _MAX_SUMMARY_CHARS - 1].rstrip() + "…"
    return title, summary
