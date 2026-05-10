"""Helpers for source evidence chunking and stable IDs."""

from __future__ import annotations

import hashlib
import re


def make_source_evidence_id(source_ref: str, chunk_index: int, evidence_hash: str) -> str:
    """Return a deterministic ID for a source evidence chunk."""
    seed = f"{source_ref.strip()}:{int(chunk_index)}:{evidence_hash.strip()}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]
    return f"se_{digest}"


def chunk_source_evidence(
    text: str,
    *,
    max_chars: int = 1200,
    overlap: int = 160,
) -> list[str]:
    """Split verbatim source text into stable, bounded chunks."""
    cleaned = text.strip()
    if not cleaned:
        return []
    max_chars = max(240, int(max_chars))
    overlap = max(0, min(int(overlap), max_chars // 3))
    if len(cleaned) <= max_chars:
        return [cleaned]

    chunks: list[str] = []
    start = 0
    length = len(cleaned)
    while start < length:
        end = min(length, start + max_chars)
        if end < length:
            window_start = start + int(max_chars * 0.55)
            split_at = max(
                cleaned.rfind("\n\n", window_start, end),
                cleaned.rfind("\n", window_start, end),
                cleaned.rfind(". ", window_start, end),
                cleaned.rfind(" ", window_start, end),
            )
            if split_at > start:
                end = split_at + (1 if cleaned[split_at : split_at + 1] == "." else 0)
        chunk = cleaned[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= length:
            break
        start = max(end - overlap, start + 1)
    return chunks


def extract_source_evidence_entities(text: str, *, limit: int = 12) -> list[str]:
    """Small deterministic entity hint extractor for evidence metadata."""
    values: set[str] = set()
    for match in re.findall(r"\b[A-Z][a-zA-Z0-9_]+(?:\s+[A-Z][a-zA-Z0-9_]+)*\b", text):
        cleaned = match.strip()
        if len(cleaned) >= 3:
            values.add(cleaned)
    for match in re.findall(r"\/[a-zA-Z0-9_.\-/]+", text):
        values.add(match)
    return sorted(values)[: max(1, int(limit))]
