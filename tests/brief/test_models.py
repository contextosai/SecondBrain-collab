"""Sanity checks for brief result dataclasses + render fallbacks."""

from __future__ import annotations

from brain.brief import (
    ConnectionRecord,
    ContradictionRecord,
    GapRecord,
    OpenQuestion,
    PatternResult,
    ThesisResult,
    render_today_extras,
    render_week,
)


def test_connection_record_roundtrips():
    rec = ConnectionRecord(
        source_slug="a",
        source_title="A",
        source_type="entity",
        target_slug="b",
        target_title="B",
        target_type="concept",
        why="cross-community link (entity ↔ concept)",
    )
    payload = rec.model_dump()
    assert payload["source_title"] == "A"
    assert payload["why"].startswith("cross-community")


def test_render_today_extras_empty_returns_empty_string():
    assert render_today_extras({}) == ""


def test_render_today_extras_emits_three_sections():
    ctx = {
        "connections": [{"source_title": "A", "target_title": "B", "why": "link"}],
        "pattern": {"insights": ["pattern X"], "sample_topics": ["alpha", "beta"]},
        "open_question": {"question": "Why?", "source": "open_loop", "detail": "vault.md:1"},
    }
    out = render_today_extras(ctx)
    assert "SURPRISING CONNECTIONS" in out
    assert "CROSS-CAPTURE PATTERN" in out
    assert "OPEN QUESTION" in out
    assert "Why?" in out


def test_render_week_includes_three_section_headers():
    md = render_week(
        {
            "emerging_thesis": {"thesis": "Test thesis.", "top_themes": ["x", "y"]},
            "contradictions": [
                {"description": "A vs B", "severity": 0.7, "memory_a": "1", "memory_b": "2"}
            ],
            "knowledge_gaps": [{"topic": "topic-x", "why": "no decision", "evidence": ["e1"]}],
        }
    )
    assert "## Emerging thesis" in md
    assert "## Contradictions" in md
    assert "## Knowledge gaps" in md
    assert "Test thesis." in md
    assert "topic-x" in md


def test_other_models_default_safely():
    assert PatternResult().insights == []
    assert OpenQuestion().question == ""
    assert ThesisResult().event_count == 0
    assert ContradictionRecord(description="x").severity == 0.0
    assert GapRecord(topic="t", why="w").evidence == []
