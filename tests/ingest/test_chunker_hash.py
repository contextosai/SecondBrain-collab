"""Stable chunk_hash and embedding-time noise removal."""

from __future__ import annotations

from pathlib import Path

from brain.ingest.chunker import Chunk, chunk_markdown
from brain.ingest.cleaners import clean_for_embedding
from brain.ingest.parser import ParsedDocument


def _doc(text: str, path: str = "/tmp/sample.md") -> ParsedDocument:
    return ParsedDocument(
        path=Path(path),
        content=text,
        doc_type="markdown",
        title="sample",
        metadata={},
    )


def test_clean_for_embedding_strips_html_comments():
    text = "Real text.\n<!-- session: abc-123 -->\nMore real text."
    cleaned = clean_for_embedding(text)
    assert "<!--" not in cleaned
    assert "session" not in cleaned
    assert "Real text" in cleaned
    assert "More real text" in cleaned


def test_clean_for_embedding_strips_frontmatter():
    text = "---\ntitle: hello\nauthor: a\n---\nBody content."
    cleaned = clean_for_embedding(text)
    assert "title:" not in cleaned
    assert cleaned.startswith("Body content")


def test_clean_for_embedding_collapses_blank_runs():
    text = "para1\n\n\n\n\npara2"
    cleaned = clean_for_embedding(text)
    assert "\n\n\n" not in cleaned
    assert "para1" in cleaned and "para2" in cleaned


def test_clean_for_embedding_handles_empty():
    assert clean_for_embedding("") == ""
    assert clean_for_embedding("   \n   ") == ""


def test_chunk_hash_is_deterministic():
    chunk = Chunk(
        content="Hello world",
        source_path=Path("/x/y.md"),
        heading="Intro",
        start_char=0,
        end_char=11,
        chunk_index=0,
    )
    h1 = chunk.chunk_hash
    h2 = chunk.chunk_hash
    assert h1 == h2
    assert len(h1) == 16


def test_chunk_hash_stable_across_cosmetic_edits():
    a = Chunk(
        content="Body.\n<!-- meta -->",
        source_path=Path("/x/y.md"),
        heading="S",
        start_char=0,
        end_char=18,
    )
    b = Chunk(
        content="Body.",
        source_path=Path("/x/y.md"),
        heading="S",
        start_char=0,
        end_char=18,
    )
    # The HTML comment is stripped before hashing, so the hash matches.
    assert a.chunk_hash == b.chunk_hash


def test_chunk_hash_differs_when_content_changes():
    a = Chunk(
        content="alpha",
        source_path=Path("/x/y.md"),
        heading="H",
        start_char=0,
        end_char=5,
    )
    b = Chunk(
        content="beta",
        source_path=Path("/x/y.md"),
        heading="H",
        start_char=0,
        end_char=4,
    )
    assert a.chunk_hash != b.chunk_hash


def test_chunk_hash_includes_source_path():
    a = Chunk(content="same", source_path=Path("/x/a.md"), start_char=0, end_char=4)
    b = Chunk(content="same", source_path=Path("/x/b.md"), start_char=0, end_char=4)
    assert a.chunk_hash != b.chunk_hash


def test_chunk_markdown_emits_chunks_with_distinct_hashes():
    md = (
        "# Section A\n\nFirst paragraph here for section A.\n\n"
        "# Section B\n\nSecond paragraph here for section B."
    )
    chunks = chunk_markdown(_doc(md))
    assert len(chunks) >= 2
    hashes = {c.chunk_hash for c in chunks}
    assert len(hashes) == len(chunks)


def test_chunk_embedding_text_is_clean():
    chunk = Chunk(
        content="Body.\n<!-- ignore me -->",
        source_path=Path("/x.md"),
    )
    assert "<!--" not in chunk.embedding_text
    assert chunk.embedding_text.strip() == "Body."
