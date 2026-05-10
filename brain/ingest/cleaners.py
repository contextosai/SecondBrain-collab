"""Noise filtering and text cleanup helpers for ingestion."""

from __future__ import annotations

import re
from dataclasses import dataclass


_LOW_SIGNAL_LINE = re.compile(
    r"^\s*(ok|okay|thanks|thank you|done|noted|sgtm|cool|sure|yes|no|sounds good)[.!]?\s*$",
    re.IGNORECASE,
)
_NAV_CHROME = re.compile(
    r"\b(home|privacy|terms|cookie|sign in|sign up|subscribe|menu|next|previous)\b",
    re.IGNORECASE,
)
_LOG_NOISE = re.compile(r"^\s*(INFO|DEBUG|TRACE|WARN|WARNING|ERROR)\b")


@dataclass(frozen=True)
class CleanedText:
    text: str
    removed_line_count: int
    duplicate_line_count: int
    low_signal_ratio: float
    lexical_density: float


def clean_capture_text(text: str) -> CleanedText:
    """Remove common low-signal lines and repeated filler."""
    raw_lines = [line.rstrip() for line in text.splitlines()]
    seen_normalized: set[str] = set()
    kept: list[str] = []
    removed = 0
    duplicates = 0
    low_signal = 0

    for line in raw_lines:
        stripped = line.strip()
        normalized = re.sub(r"\s+", " ", stripped.lower())
        if not stripped:
            if kept and kept[-1]:
                kept.append("")
            continue
        if _LOW_SIGNAL_LINE.match(stripped):
            removed += 1
            low_signal += 1
            continue
        if _LOG_NOISE.match(stripped) and len(stripped.split()) < 8:
            removed += 1
            low_signal += 1
            continue
        if _NAV_CHROME.search(stripped) and len(stripped.split()) <= 6:
            removed += 1
            low_signal += 1
            continue
        if normalized in seen_normalized:
            duplicates += 1
            continue
        seen_normalized.add(normalized)
        kept.append(line)

    cleaned = "\n".join(kept).strip()
    words = re.findall(r"[a-zA-Z0-9_]+", cleaned)
    unique = {word.lower() for word in words}
    lexical_density = (len(unique) / len(words)) if words else 0.0
    total_nonempty = max(1, len([line for line in raw_lines if line.strip()]))
    low_signal_ratio = (low_signal + duplicates) / total_nonempty
    return CleanedText(
        text=cleaned,
        removed_line_count=removed,
        duplicate_line_count=duplicates,
        low_signal_ratio=low_signal_ratio,
        lexical_density=lexical_density,
    )


_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_FRONTMATTER_RE = re.compile(r"\A---\n.*?\n---\n", re.DOTALL)
_TRAILING_WS_RE = re.compile(r"[ \t]+\n")
_MULTI_BLANK_RE = re.compile(r"\n{3,}")


def clean_for_embedding(text: str, *, strip_frontmatter: bool = True) -> str:
    """Return a copy of ``text`` with embedding-noise removed.

    Removes:
      - HTML comments (<!-- ... -->), which often carry session UUIDs,
        transcript paths, or build metadata that pollute embeddings while
        adding no semantic signal.
      - Leading YAML frontmatter (``---\\nkey: value\\n---``), since most
        frontmatter encodes structured metadata that's better filtered on
        than embedded.
      - Trailing whitespace on each line.
      - Runs of 3+ blank lines collapsed to a single blank line pair.

    The original document is left untouched — callers should pass the
    cleaned text to the embedder while keeping the raw text for display
    and recall.
    """
    if not text:
        return ""
    body = text
    if strip_frontmatter:
        body = _FRONTMATTER_RE.sub("", body, count=1)
    body = _HTML_COMMENT_RE.sub("", body)
    body = _TRAILING_WS_RE.sub("\n", body)
    body = _MULTI_BLANK_RE.sub("\n\n", body)
    return body.strip()
