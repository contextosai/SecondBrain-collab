"""Unit tests for render_turn() — verifies section routing without a live terminal."""

from __future__ import annotations

from unittest.mock import patch


from brain.travel.turn_report import (
    CompositionBlock,
    ConsiderationBlock,
    TurnReport,
    ViewSpec,
)
from brain.travel.renderer import render_turn, _truncate, _redact_context


# ── Helper ────────────────────────────────────────────────────────────


def _make_report(**kwargs) -> TurnReport:
    defaults = {"final_answer": "Test answer"}
    defaults.update(kwargs)
    return TurnReport(**defaults)


def _patched_render(report: TurnReport, view: ViewSpec) -> list[str]:
    """Call render_turn with a mock Console and collect printed Panel titles."""
    printed: list[str] = []

    class _FakeConsole:
        def print(self, obj, **_kw):
            # Collect the title if it's a Panel; else collect str(obj)
            title = getattr(obj, "title", None)
            if title:
                printed.append(str(title))
            else:
                printed.append(str(obj))

    with patch("brain.travel.renderer.Console", return_value=_FakeConsole()):
        render_turn(report, view)

    return printed


# ── _truncate ─────────────────────────────────────────────────────────


def test_truncate_short_string():
    assert _truncate("hello", 10) == "hello"


def test_truncate_long_string():
    result = _truncate("a" * 20, 10)
    assert result.startswith("a" * 10)
    assert "truncated" in result


# ── _redact_context ───────────────────────────────────────────────────


def test_redact_context_replaces_embeddings():
    ctx = {"user": {"embeddings": {"profile": [0.1, 0.2, 0.3], "trip": [0.4]}}}
    redacted = _redact_context(ctx)
    for v in redacted["user"]["embeddings"].values():
        assert v == "<redacted_embedding>"


def test_redact_context_leaves_non_embedding_fields():
    ctx = {"user": {"name": "Alice", "embeddings": {"x": [1.0]}}}
    redacted = _redact_context(ctx)
    assert redacted["user"]["name"] == "Alice"


def test_redact_context_no_mutation():
    ctx = {"user": {"embeddings": {"x": [1.0]}}}
    original = ctx["user"]["embeddings"]["x"]
    _redact_context(ctx)
    assert ctx["user"]["embeddings"]["x"] == original


def test_redact_context_no_embeddings_key():
    ctx = {"user": {"name": "Bob"}, "session": {}}
    result = _redact_context(ctx)
    assert result["user"]["name"] == "Bob"


# ── render_turn — section routing ────────────────────────────────────


def test_render_only_answer_section():
    report = _make_report()
    view = ViewSpec(sections=frozenset({"answer"}))
    titles = _patched_render(report, view)
    assert any("Travel Answer" in t for t in titles)
    assert not any("CONTENT" in t for t in titles)
    assert not any("CONTEXT" in t for t in titles)


def test_render_content_section_shown():
    report = _make_report(content={"entities": ["Goa"]})
    view = ViewSpec(sections=frozenset({"answer", "content"}))
    titles = _patched_render(report, view)
    assert any("CONTENT" in t for t in titles)


def test_render_content_skipped_when_none():
    report = _make_report(content=None)
    view = ViewSpec(sections=frozenset({"answer", "content"}))
    titles = _patched_render(report, view)
    assert not any("CONTENT" in t for t in titles)


def test_render_context_section_redacted():
    ctx_data = {"user": {"embeddings": {"x": [0.1, 0.2]}}}
    report = _make_report(context=ctx_data)
    view = ViewSpec(sections=frozenset({"context"}), redact=True)

    captured_text: list[str] = []

    class _FakeConsole:
        def print(self, obj, **_kw):
            text = getattr(obj, "renderable", str(obj))
            captured_text.append(str(text))

    with patch("brain.travel.renderer.Console", return_value=_FakeConsole()):
        render_turn(report, view)

    combined = " ".join(captured_text)
    assert "<redacted_embedding>" in combined


def test_render_plan_section():
    comp = CompositionBlock(plan={"steps": ["search", "rank"]})
    report = _make_report(composition=comp)
    view = ViewSpec(sections=frozenset({"plan"}))
    titles = _patched_render(report, view)
    assert any("PLAN" in t for t in titles)


def test_render_composition_section():
    comp = CompositionBlock(phases=[{"phase": "think"}])
    report = _make_report(composition=comp)
    view = ViewSpec(sections=frozenset({"composition"}))
    titles = _patched_render(report, view)
    assert any("COMPOSITION" in t for t in titles)


def test_render_composition_excludes_plan_when_plan_also_shown():
    """When both plan and composition are in sections, plan panel shows, comp omits plan key."""
    comp = CompositionBlock(plan={"steps": [1]}, phases=[{"phase": "act"}])
    report = _make_report(composition=comp)
    view = ViewSpec(sections=frozenset({"plan", "composition"}))

    printed_renderables: list[str] = []

    class _FakeConsole:
        def print(self, obj, **_kw):
            printed_renderables.append(str(getattr(obj, "renderable", "")))

    with patch("brain.travel.renderer.Console", return_value=_FakeConsole()):
        render_turn(report, view)

    # The composition renderable should NOT contain "plan" key (already shown in plan panel)
    composition_renderable = next((r for r in printed_renderables if '"phases"' in r), "")
    assert '"plan"' not in composition_renderable


def test_render_consideration_section():
    consid = ConsiderationBlock(decisions=[{"id": "d1"}])
    report = _make_report(consideration=consid)
    view = ViewSpec(sections=frozenset({"consideration"}))
    titles = _patched_render(report, view)
    assert any("CONSIDERATION" in t for t in titles)


def test_render_no_sections_renders_nothing():
    report = _make_report()
    view = ViewSpec(sections=frozenset())
    titles = _patched_render(report, view)
    assert titles == []


def test_render_debug_view_renders_all_populated_sections():
    comp = CompositionBlock(plan={"steps": []}, phases=[])
    consid = ConsiderationBlock(decisions=[])
    report = _make_report(
        content={"entities": []},
        context={"user": {}},
        composition=comp,
        consideration=consid,
    )
    view = ViewSpec(
        sections=frozenset({"answer", "content", "context", "composition", "consideration", "plan"})
    )
    titles = _patched_render(report, view)
    assert any("Travel Answer" in t for t in titles)
    assert any("CONTENT" in t for t in titles)
    assert any("CONTEXT" in t for t in titles)
    assert any("COMPOSITION" in t for t in titles)
    assert any("CONSIDERATION" in t for t in titles)
