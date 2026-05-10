"""Document chunking strategies."""

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .cleaners import clean_for_embedding
from .entities import extract_entities, extract_relations
from .parser import ParsedDocument
from .quality import score_chunk

# Obsidian-style wikilink: [[Page]], [[Page|alias]], [[Page#heading]],
# [[Page#^block]]. We keep only the page reference (everything before the
# first ``#`` or ``|``).
_WIKILINK_RE = re.compile(r"\[\[([^\]\|#]+?)(?:[#\|][^\]]*)?\]\]")


@dataclass
class Chunk:
    """A chunk of text with source information."""

    content: str
    source_path: Path
    heading: Optional[str] = None  # For markdown: the section heading
    start_char: int = 0
    end_char: int = 0
    chunk_index: int = 0
    doc_title: Optional[str] = None
    # Frontmatter / connector-supplied fields that should travel with the
    # chunk into the vector store. Keys are surfaced in ``add_chunks`` so
    # downstream filters and Obsidian-aware retrieval can use them.
    extra_metadata: dict = field(default_factory=dict)

    @property
    def quality_score(self) -> float:
        """Signal-density score in [0, 1] computed from chunk text.

        Cached at first access; recomputed if content is replaced (since
        Chunk is a dataclass with no frozen=True, callers can mutate but
        should be aware the score is computed lazily from current content).
        """
        return score_chunk(self.content)

    @property
    def entities(self) -> list[str]:
        """Deterministic entity extraction over the chunk content.

        Gated by quality_score: chunks below the noise threshold (0.3) skip
        extraction since their entities are likely junk anyway.
        """
        if self.quality_score < 0.3:
            return []
        return extract_entities(self.content)

    @property
    def relations(self) -> list[tuple[str, str, str]]:
        """Co-occurrence relations between entities in the chunk.

        Returns ``(subject, predicate, object)`` triples. Predicate is the
        connecting verb when one was identified, else ``"co_occurs_with"``.
        """
        ents = self.entities
        if len(ents) < 2:
            return []
        return [r.to_tuple() for r in extract_relations(self.content, ents)]

    @property
    def wikilinks(self) -> list[str]:
        """Obsidian-style ``[[Page]]`` / ``[[Page|alias]]`` / ``[[Page#h]]``
        references found in the chunk body.

        Page targets are returned in document order, de-duplicated. The
        anchor (``#heading``) and alias (``|label``) are stripped — the
        link is *to* the page. Used by ``WikiGraph`` so that author-written
        wikilinks become real graph edges, not just text.
        """
        seen: set[str] = set()
        out: list[str] = []
        for m in _WIKILINK_RE.finditer(self.content):
            target = m.group(1).strip()
            if not target or target in seen:
                continue
            seen.add(target)
            out.append(target)
        return out

    @property
    def anchor(self) -> str:
        """Return a file anchor string for citations."""
        anchor = str(self.source_path)
        if self.heading:
            # Create a slug from heading for anchor
            slug = re.sub(r"[^a-z0-9]+", "-", self.heading.lower()).strip("-")
            anchor += f"#{slug}"
        return anchor

    @property
    def embedding_text(self) -> str:
        """Content prepared for embedding — HTML comments and frontmatter
        stripped, blank-line runs collapsed. Storage and display still use
        ``content``; only the embedder sees this cleaned form."""
        return clean_for_embedding(self.content)

    @property
    def chunk_hash(self) -> str:
        """Stable 16-hex-char hash that lets the ingest pipeline skip
        re-embedding chunks it already knows about.

        Composed from source path + heading + char-range + cleaned
        content, so cosmetic edits (whitespace, comments) within an
        otherwise-unchanged section do not bust the cache, while real
        content edits do.
        """
        payload = "\x1f".join(
            [
                str(self.source_path),
                self.heading or "",
                str(int(self.start_char)),
                str(int(self.end_char)),
                self.embedding_text,
            ]
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _normalize_whitespace(text: str) -> str:
    # Keep paragraph boundaries while removing excessive blank lines.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _split_paragraph_sentences(paragraph: str) -> list[str]:
    # Split into sentence-like units for semantically cleaner boundaries.
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"\'])", paragraph)
    return [p.strip() for p in parts if p and p.strip()]


def _split_long_unit(unit: str, max_chunk_size: int) -> list[str]:
    if len(unit) <= max_chunk_size:
        return [unit]
    pieces: list[str] = []
    start = 0
    while start < len(unit):
        end = min(len(unit), start + max_chunk_size)
        if end < len(unit):
            boundary = unit.rfind(" ", start + max_chunk_size // 2, end)
            if boundary > start:
                end = boundary
        chunk = unit[start:end].strip()
        if chunk:
            pieces.append(chunk)
        start = end
    return pieces


def _semantic_units(text: str, max_chunk_size: int) -> list[str]:
    units: list[str] = []
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p and p.strip()]
    for para in paragraphs:
        if len(para) <= max_chunk_size:
            units.append(para)
            continue
        sentences = _split_paragraph_sentences(para)
        if len(sentences) <= 1:
            units.extend(_split_long_unit(para, max_chunk_size))
            continue
        for sent in sentences:
            units.extend(_split_long_unit(sent, max_chunk_size))
    return units


def _safe_scalar_metadata(metadata: dict) -> dict:
    """Filter ``metadata`` to scalar / list-of-scalar entries safe for the
    vector store. Drops nested dicts, callables, and exotic types so the
    Chroma/LanceDB metadata column stays well-typed."""
    out: dict = {}
    for k, v in (metadata or {}).items():
        key = str(k)
        if isinstance(v, (str, int, float, bool)) or v is None:
            out[key] = v
        elif isinstance(v, list) and all(
            isinstance(item, (str, int, float, bool)) for item in v
        ):
            out[key] = list(v)
    return out


def _assemble_chunks(
    doc: ParsedDocument,
    units: list[str],
    heading: Optional[str],
    chunk_index_start: int,
    chunk_size: int,
    overlap: int,
) -> tuple[list[Chunk], int]:
    chunks: list[Chunk] = []
    if not units:
        return chunks, chunk_index_start

    chunk_index = chunk_index_start
    cursor = 0
    current_parts: list[str] = []
    current_len = 0
    end_char = 0
    doc_extra_metadata = _safe_scalar_metadata(doc.metadata)

    def flush() -> None:
        nonlocal chunk_index, cursor, current_parts, current_len, end_char
        if not current_parts:
            return
        text = "\n\n".join(current_parts).strip()
        if not text:
            current_parts = []
            current_len = 0
            return
        start_char = max(0, cursor - len(text))
        end_char = start_char + len(text)
        chunks.append(
            Chunk(
                content=text,
                source_path=doc.path,
                heading=heading,
                start_char=start_char,
                end_char=end_char,
                chunk_index=chunk_index,
                doc_title=doc.title,
                extra_metadata=dict(doc_extra_metadata),
            )
        )
        chunk_index += 1

        if overlap > 0:
            overlap_parts: list[str] = []
            overlap_len = 0
            for part in reversed(current_parts):
                next_len = len(part) + (2 if overlap_parts else 0)
                if overlap_len + next_len > overlap:
                    break
                overlap_parts.insert(0, part)
                overlap_len += next_len
            current_parts = overlap_parts
            current_len = sum(len(p) for p in current_parts) + max(0, len(current_parts) - 1) * 2
        else:
            current_parts = []
            current_len = 0

    for unit in units:
        unit_len = len(unit)
        if not current_parts:
            current_parts = [unit]
            current_len = unit_len
        elif current_len + 2 + unit_len <= chunk_size:
            current_parts.append(unit)
            current_len += 2 + unit_len
        else:
            flush()
            if not current_parts:
                current_parts = [unit]
                current_len = unit_len
            elif current_len + 2 + unit_len <= chunk_size:
                current_parts.append(unit)
                current_len += 2 + unit_len
            else:
                # If overlap is already too large, start clean with this unit.
                current_parts = [unit]
                current_len = unit_len
        cursor += unit_len + 2

    flush()
    return chunks, chunk_index


def chunk_markdown(
    doc: ParsedDocument, max_chunk_size: int = 1100, overlap: int = 180
) -> list[Chunk]:
    """Chunk markdown by heading sections, then sentence/paragraph semantic windows."""
    content = _normalize_whitespace(doc.content)
    if not content:
        return []

    heading_pattern = re.compile(r"^(#{1,6})\s+(.+)$")
    sections: list[tuple[Optional[str], str]] = []
    current_heading: Optional[str] = None
    current_lines: list[str] = []

    for line in content.split("\n"):
        match = heading_pattern.match(line)
        if match:
            if current_lines:
                sections.append((current_heading, "\n".join(current_lines).strip()))
            current_heading = match.group(2).strip()
            current_lines = [line]
        else:
            current_lines.append(line)
    if current_lines:
        sections.append((current_heading, "\n".join(current_lines).strip()))

    chunks: list[Chunk] = []
    chunk_index = 0
    for heading, section_text in sections:
        units = _semantic_units(section_text, max_chunk_size=max_chunk_size)
        section_chunks, chunk_index = _assemble_chunks(
            doc=doc,
            units=units,
            heading=heading,
            chunk_index_start=chunk_index,
            chunk_size=max_chunk_size,
            overlap=overlap,
        )
        chunks.extend(section_chunks)

    return chunks


def chunk_fixed_size(
    doc: ParsedDocument, chunk_size: int = 1100, overlap: int = 180
) -> list[Chunk]:
    """Chunk non-markdown content into semantic windows with overlap."""
    content = _normalize_whitespace(doc.content)
    if not content:
        return []
    units = _semantic_units(content, max_chunk_size=chunk_size)
    chunks, _ = _assemble_chunks(
        doc=doc,
        units=units,
        heading=None,
        chunk_index_start=0,
        chunk_size=chunk_size,
        overlap=overlap,
    )
    return chunks


def chunk_document(
    doc: ParsedDocument, max_chunk_size: int = 1100, overlap: int = 180
) -> list[Chunk]:
    """Chunk a document using the appropriate strategy based on type."""
    if doc.doc_type == "markdown":
        return chunk_markdown(doc, max_chunk_size=max_chunk_size, overlap=overlap)
    return chunk_fixed_size(doc, chunk_size=max_chunk_size, overlap=overlap)
