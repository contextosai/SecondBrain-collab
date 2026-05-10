"""Tests for improved semantic chunking strategy."""

from __future__ import annotations

from pathlib import Path

from brain.ingest.chunker import chunk_document
from brain.ingest.parser import ParsedDocument


def test_markdown_chunking_preserves_heading_and_overlap():
    content = (
        "# Weekly Planning\n\n"
        "This is a planning section with enough text to require chunking. "
        "We need to define goals, milestones, dependencies, and sequencing. "
        "The workflow should stay practical and minimize context switching.\n\n"
        "Next we capture review criteria. The plan should include measurable outcomes. "
        "It should also define rollback decisions and communication steps."
    )
    doc = ParsedDocument(
        path=Path("vault/plan.md"),
        content=content,
        title="Plan",
        doc_type="markdown",
    )

    chunks = chunk_document(doc, max_chunk_size=180, overlap=60)

    assert len(chunks) >= 2
    assert all(c.heading == "Weekly Planning" for c in chunks)
    assert chunks[0].content != chunks[1].content


def test_text_chunking_splits_large_content_semantically():
    content = (
        "Sentence one introduces the topic. Sentence two adds details. "
        "Sentence three discusses tradeoffs. Sentence four explains risks. "
        "Sentence five provides recommendations."
    )
    doc = ParsedDocument(
        path=Path("vault/note.txt"),
        content=content,
        title="Note",
        doc_type="text",
    )

    chunks = chunk_document(doc, max_chunk_size=90, overlap=30)

    assert len(chunks) >= 2
    assert all(len(c.content) <= 120 for c in chunks)
    assert chunks[0].content.endswith(".")
