"""Obsidian-flavour chunk metadata: wikilinks + frontmatter propagation."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.ingest.chunker import _safe_scalar_metadata, chunk_document
from brain.ingest.parser import parse_markdown


def _write(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "note.md"
    p.write_text(body, encoding="utf-8")
    return p


def test_safe_scalar_metadata_filters_nested_dicts():
    out = _safe_scalar_metadata(
        {
            "title": "ok",
            "tags": ["a", "b"],
            "score": 1.5,
            "active": True,
            "nested": {"k": "v"},
            "callable": lambda: 1,
        }
    )
    assert out == {"title": "ok", "tags": ["a", "b"], "score": 1.5, "active": True}


def test_wikilink_extraction_handles_page_alias_heading_block(tmp_path: Path):
    p = _write(
        tmp_path,
        "# Notes\n"
        "Reference [[platform-readiness]] and the [[migration-cutover|cutover]].\n"
        "Also see [[architecture#decisions]] and the orphan [[#^block-id]].\n",
    )
    doc = parse_markdown(p)
    chunks = chunk_document(doc)
    assert chunks
    links = chunks[0].wikilinks
    assert "platform-readiness" in links
    assert "migration-cutover" in links
    assert "architecture" in links
    # `[[#^block-id]]` has no page name — must NOT pollute the link list.
    assert all("^" not in lnk for lnk in links)


def test_wikilinks_deduplicated_in_order(tmp_path: Path):
    p = _write(tmp_path, "[[a]] then [[b]] then [[a]] then [[c]] and [[b]] again\n")
    doc = parse_markdown(p)
    chunks = chunk_document(doc)
    assert chunks[0].wikilinks == ["a", "b", "c"]


def test_frontmatter_propagates_into_chunk_extra_metadata(tmp_path: Path):
    p = _write(
        tmp_path,
        "---\n"
        "title: Real note\n"
        "tags: [obsidian, secondbrain]\n"
        "aliases: [test, note]\n"
        "status: draft\n"
        "nested:\n"
        "  bad: should be filtered\n"
        "---\n\n"
        "# Body\nplain text\n",
    )
    doc = parse_markdown(p)
    chunks = chunk_document(doc)
    assert chunks
    extra = chunks[0].extra_metadata
    assert extra["title"] == "Real note"
    assert extra["tags"] == ["obsidian", "secondbrain"]
    assert extra["aliases"] == ["test", "note"]
    assert extra["status"] == "draft"
    assert "nested" not in extra


def test_no_frontmatter_yields_empty_extra_metadata(tmp_path: Path):
    p = _write(tmp_path, "# Heading\nbody only, no yaml\n")
    doc = parse_markdown(p)
    chunks = chunk_document(doc)
    assert chunks[0].extra_metadata == {}


def test_no_wikilinks_returns_empty_list(tmp_path: Path):
    p = _write(tmp_path, "Just prose, no double brackets.\n")
    doc = parse_markdown(p)
    chunks = chunk_document(doc)
    assert chunks[0].wikilinks == []
