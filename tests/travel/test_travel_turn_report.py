"""Unit tests for TurnReport, ViewSpec, PRESETS, and resolve_view."""

from __future__ import annotations

import pytest

from brain.travel.turn_report import (
    PRESETS,
    CompositionBlock,
    ConsiderationBlock,
    TurnReport,
    ToolCallTrace,
    ViewSpec,
    resolve_view,
)


# ── ViewSpec defaults ─────────────────────────────────────────────────


def test_viewspec_defaults():
    v = ViewSpec()
    assert "answer" in v.sections
    assert v.redact is True
    assert v.max_chars == 4000


def test_viewspec_frozen():
    v = ViewSpec()
    with pytest.raises((AttributeError, TypeError)):
        v.redact = False  # type: ignore[misc]


# ── PRESETS ───────────────────────────────────────────────────────────


def test_presets_user():
    assert PRESETS["user"] == {"answer"}


def test_presets_debug_all_sections():
    debug = PRESETS["debug"]
    for section in ("answer", "content", "context", "composition", "consideration", "plan"):
        assert section in debug


def test_presets_audit():
    assert PRESETS["audit"] == {"answer", "content", "consideration"}


def test_presets_ops():
    assert PRESETS["ops"] == {"answer", "composition", "plan"}


# ── resolve_view ──────────────────────────────────────────────────────


def test_resolve_view_default_preset():
    v = resolve_view()
    assert v.sections == frozenset({"answer"})


def test_resolve_view_debug_preset():
    v = resolve_view(preset="debug")
    for section in ("answer", "content", "context", "composition", "consideration", "plan"):
        assert section in v.sections


def test_resolve_view_show_adds_section():
    v = resolve_view(show="content", base_spec=ViewSpec())
    assert "answer" in v.sections
    assert "content" in v.sections


def test_resolve_view_hide_removes_section():
    v = resolve_view(preset="debug", hide="context")
    assert "context" not in v.sections
    assert "answer" in v.sections


def test_resolve_view_base_spec_without_preset():
    base = ViewSpec(sections=frozenset({"answer", "content"}))
    v = resolve_view(show="plan", base_spec=base)
    assert "answer" in v.sections
    assert "content" in v.sections
    assert "plan" in v.sections


def test_resolve_view_preset_overrides_base_spec():
    base = ViewSpec(sections=frozenset({"answer", "content"}))
    v = resolve_view(preset="user", base_spec=base)
    # When preset is given, base_spec.sections are ignored; start fresh from preset
    assert v.sections == frozenset({"answer"})


def test_resolve_view_show_multiple_sections():
    v = resolve_view(show="content,context,plan")
    assert "content" in v.sections
    assert "context" in v.sections
    assert "plan" in v.sections
    assert "answer" in v.sections  # user preset default


def test_resolve_view_hide_multiple_sections():
    v = resolve_view(preset="debug", hide="context,consideration")
    assert "context" not in v.sections
    assert "consideration" not in v.sections
    assert "answer" in v.sections


def test_resolve_view_preserves_redact_from_base():
    base = ViewSpec(redact=False)
    v = resolve_view(show="content", base_spec=base)
    assert v.redact is False


# ── TurnReport ────────────────────────────────────────────────────────


def test_turn_report_minimal():
    r = TurnReport(final_answer="Hello")
    assert r.final_answer == "Hello"
    assert r.content is None
    assert r.context is None
    assert r.composition is None
    assert r.consideration is None


def test_turn_report_to_dict_minimal():
    r = TurnReport(final_answer="Test answer")
    d = r.to_dict()
    assert d["final_answer"] == "Test answer"
    assert "content" not in d
    assert "context" not in d
    assert "composition" not in d
    assert "consideration" not in d


def test_turn_report_to_dict_with_content():
    r = TurnReport(final_answer="X", content={"entities": []})
    d = r.to_dict()
    assert "content" in d
    assert d["content"] == {"entities": []}


def test_turn_report_to_dict_with_composition():
    comp = CompositionBlock(plan={"steps": []})
    r = TurnReport(final_answer="X", composition=comp)
    d = r.to_dict()
    assert "composition" in d
    assert d["composition"]["plan"] == {"steps": []}


def test_turn_report_to_dict_with_consideration():
    consid = ConsiderationBlock(decisions=[{"id": "d1"}], applied_preferences={"k": "v"})
    r = TurnReport(final_answer="X", consideration=consid)
    d = r.to_dict()
    assert "consideration" in d
    assert d["consideration"]["decisions"] == [{"id": "d1"}]


# ── CompositionBlock ──────────────────────────────────────────────────


def test_composition_block_to_dict():
    trace = ToolCallTrace(tool="search", input={"q": "goa"})
    comp = CompositionBlock(plan={"steps": [1]}, tool_trace=[trace], phases=[{"phase": "think"}])
    d = comp.to_dict()
    assert d["plan"] == {"steps": [1]}
    assert len(d["tool_trace"]) == 1
    assert d["tool_trace"][0]["tool"] == "search"
    assert d["phases"] == [{"phase": "think"}]


# ── ToolCallTrace ─────────────────────────────────────────────────────


def test_tool_call_trace_to_dict_omits_none():
    t = ToolCallTrace(tool="search", input={})
    d = t.to_dict()
    assert "tool" in d
    assert "latency_ms" not in d
    assert "error" not in d
    assert d["ok"] is True


def test_tool_call_trace_to_dict_with_error():
    t = ToolCallTrace(tool="search", input={}, ok=False, error="timeout")
    d = t.to_dict()
    assert d["ok"] is False
    assert d["error"] == "timeout"


# ── ConsiderationBlock ────────────────────────────────────────────────


def test_consideration_block_to_dict():
    c = ConsiderationBlock(
        decisions=[{"decision_id": "d1"}],
        applied_preferences={"direct_flights_only": True},
    )
    d = c.to_dict()
    assert d["decisions"] == [{"decision_id": "d1"}]
    assert d["applied_preferences"]["direct_flights_only"] is True
    assert d["outcome_hooks"] == []
