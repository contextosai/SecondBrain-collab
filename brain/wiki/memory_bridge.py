"""Bridge that writes wiki pages into the long-term memory layer as
sub-page chunks, and surfaces chunk-level search results back to the
wiki querier.

Why
---
Wiki pages can run to thousands of characters (synthesis pages especially).
Page-level vector scores dilute against the whole body, so a precise
question about one paragraph may rank a long synthesis page below a short
entity page even when the relevant passage is inside the synthesis.

Writing chunks into ``LongTermMemory`` with ``category="wiki"`` lets the
existing FTS5/BM25 + semantic index do pinpoint retrieval, and the bridge
folds chunk hits back to their parent slug for the querier to fuse with
its other rank lists.

Design
------
- One ``LongTermMemory`` row per chunk. ``metadata`` carries
  ``{slug, title, page_type, chunk_index, chunk_total, page_content_hash}``.
- ``write_page`` is idempotent: it deletes any existing rows for the slug
  and re-writes from scratch. Cheap because ``ltm_list(category="wiki")``
  followed by Python-side filtering by slug is bounded by wiki size.
- ``MemoryWriter.write_many`` does the actual writes with
  ``tier_override=LTM_ACTIVE`` — wiki content is curated so it bypasses
  the threshold gate, only dedup-by-hash applies.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from brain.ingest.memory_writer import MemoryTier, MemoryWriter, MemoryWriteRequest
from brain.memory import content_hash

from .models import WikiPage

if TYPE_CHECKING:  # pragma: no cover - typing only
    from brain.memory.store import MemoryStore

# Wiki content lives under this category in long_term_memories so other
# memory consumers can filter it in or out.
WIKI_LTM_CATEGORY = "wiki"

# Target chunk size in characters. Tuned to roughly one paragraph or one
# subsection — small enough that a chunk is about a single idea, large
# enough that BM25 has signal to work with.
_CHUNK_CHARS = 1200
# Pages shorter than this are written as a single chunk (no splitting).
_MIN_CHUNK_PAGE_CHARS = 1500


class WikiMemoryBridge:
    """Funnel for wiki pages → long-term memory chunks."""

    def __init__(
        self,
        memory_writer: MemoryWriter,
        memory_store: "MemoryStore",
        *,
        category: str = WIKI_LTM_CATEGORY,
        chunk_chars: int = _CHUNK_CHARS,
    ) -> None:
        self._writer = memory_writer
        self._store = memory_store
        self._category = category
        self._chunk_chars = max(300, int(chunk_chars))

    # ------------------------------------------------------------------
    # Write path
    # ------------------------------------------------------------------

    def write_page(self, page: WikiPage) -> list[str]:
        """Replace all LTM rows for this slug with fresh chunks.

        Returns the list of memory_ids actually written (excludes dedup
        skips). Best-effort: any failure short-circuits with empty list
        so wiki writes never block on memory-layer issues.
        """
        try:
            self._delete_existing(page.slug)
        except Exception:
            return []

        chunks = _chunk_body(page.body, self._chunk_chars)
        if not chunks:
            return []

        page_hash = content_hash(page.body)
        reqs: list[MemoryWriteRequest] = []
        for index, chunk in enumerate(chunks):
            metadata = {
                "slug": page.slug,
                "title": page.title,
                "page_type": page.page_type.value,
                "chunk_index": index,
                "chunk_total": len(chunks),
                "page_content_hash": page_hash,
                "namespace": "wiki",
            }
            reqs.append(
                MemoryWriteRequest(
                    content=chunk,
                    category=self._category,
                    importance=float(page.confidence),
                    source_type="wiki",
                    entities=list(page.tags),
                    metadata=metadata,
                    tier_override=MemoryTier.LTM_ACTIVE,
                )
            )

        try:
            results = self._writer.write_many(reqs)
        except Exception:
            return []
        return [r.memory_id for r in results if r.memory_id]

    def delete_page(self, slug: str) -> int:
        """Remove all LTM rows for this slug. Returns the number deleted."""
        try:
            return self._delete_existing(slug)
        except Exception:
            return 0

    def _delete_existing(self, slug: str) -> int:
        # ltm_list returns by importance/recency; for wiki rows we just
        # need everything in the category — pull a generous limit and
        # filter in Python. Wiki size is bounded enough that this is fine.
        existing = self._store.ltm_list(category=self._category, limit=10_000)
        deleted = 0
        for mem in existing:
            if (mem.metadata or {}).get("slug") == slug:
                try:
                    self._store.ltm_delete(mem.memory_id)
                    deleted += 1
                except Exception:
                    continue
        return deleted

    # ------------------------------------------------------------------
    # Read path
    # ------------------------------------------------------------------

    def search_chunks(self, query: str, top_k: int = 24) -> dict[str, float]:
        """Return ``{slug: best_chunk_score}`` for the query.

        Uses the LTM FTS index so this benefits from the same BM25
        ranking the rest of the memory layer relies on. Scores are
        normalized inside ``ltm_search_fts`` and folded by ``max()``
        per slug — a slug's score is its strongest chunk hit.
        """
        if not query or not query.strip():
            return {}
        try:
            rows = self._store.ltm_search_fts(
                query, top_k=max(int(top_k), 1), category=self._category
            )
        except Exception:
            return {}

        slug_scores: dict[str, float] = {}
        for row in rows:
            mem = self._store.ltm_get(row.memory_id)
            if mem is None:
                continue
            slug = (mem.metadata or {}).get("slug")
            if not slug:
                continue
            score = float(row.score)
            if score > slug_scores.get(slug, 0.0):
                slug_scores[slug] = score
        return slug_scores


# ---------------------------------------------------------------------------
# Chunking
# ---------------------------------------------------------------------------

_HEADING_RE = re.compile(r"^(#{1,6})\s+", re.MULTILINE)


def _chunk_body(body: str, target_chars: int) -> list[str]:
    """Split a markdown body into roughly ``target_chars``-sized chunks.

    Preference order: split on headings, then blank lines, then hard char
    boundary. Each chunk is at least one full paragraph; we never split
    mid-sentence. Pages below ``_MIN_CHUNK_PAGE_CHARS`` return as one
    chunk so short pages aren't fragmented for no benefit.
    """
    text = (body or "").strip()
    if not text:
        return []
    if len(text) < _MIN_CHUNK_PAGE_CHARS:
        return [text]

    # Split on headings first — markdown sections are natural units.
    sections = _split_on_headings(text)

    # Re-chunk any section that is still longer than ~2x target.
    chunks: list[str] = []
    for section in sections:
        if len(section) <= target_chars * 2:
            chunks.append(section)
            continue
        chunks.extend(_split_on_paragraphs(section, target_chars))
    return [c.strip() for c in chunks if c.strip()]


def _split_on_headings(text: str) -> list[str]:
    matches = list(_HEADING_RE.finditer(text))
    if not matches:
        return [text]
    sections: list[str] = []
    # Preamble before the first heading, if any.
    first_start = matches[0].start()
    if first_start > 0:
        sections.append(text[:first_start])
    for idx, m in enumerate(matches):
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        sections.append(text[m.start() : end])
    return sections


def _split_on_paragraphs(text: str, target_chars: int) -> list[str]:
    paragraphs = re.split(r"\n\s*\n", text)
    chunks: list[str] = []
    buf: list[str] = []
    buf_len = 0
    for para in paragraphs:
        plen = len(para)
        if buf_len + plen > target_chars and buf:
            chunks.append("\n\n".join(buf))
            buf = [para]
            buf_len = plen
        else:
            buf.append(para)
            buf_len += plen + 2  # account for separator
    if buf:
        chunks.append("\n\n".join(buf))
    return chunks


__all__ = ["WikiMemoryBridge", "WIKI_LTM_CATEGORY"]
