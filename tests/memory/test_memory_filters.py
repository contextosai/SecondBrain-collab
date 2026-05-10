"""Operator-syntax filter compiler for long-term memory queries."""

from __future__ import annotations

import pytest

from brain.memory.filters import FilterParseError, compile_filter
from brain.memory.models import LongTermMemory
from brain.memory.store import content_hash

from tests.memory.helpers import memory_store


def test_compile_empty_filter_returns_empty_fragment():
    result = compile_filter(None)
    assert result.is_empty()
    assert result.params == ()

    result = compile_filter({})
    assert result.is_empty()


def test_compile_eq_scalar_creates_simple_clause():
    result = compile_filter({"category": "preference"})
    assert "category" in result.sql
    assert "=" in result.sql
    assert result.params == ("preference",)


def test_compile_comparison_operators():
    result = compile_filter({"importance": {"gte": 0.7}})
    assert ">=" in result.sql
    assert result.params == (0.7,)


def test_compile_in_operator_renders_placeholders():
    result = compile_filter({"category": {"in": ["habit", "preference"]}})
    assert " IN (" in result.sql
    assert result.params == ("habit", "preference")


def test_compile_icontains_lower_wraps():
    result = compile_filter({"content": {"icontains": "VegETARIAN"}})
    assert "LOWER(" in result.sql
    # The operand stays in original casing — the SQL LOWER() handles the column side.
    assert result.params == ("%VegETARIAN%",)


def test_compile_logical_and():
    result = compile_filter({"AND": [{"category": "habit"}, {"importance": {"gt": 0.5}}]})
    assert " AND " in result.sql
    assert result.params == ("habit", 0.5)


def test_compile_logical_or():
    result = compile_filter({"OR": [{"category": "habit"}, {"is_static": True}]})
    assert " OR " in result.sql
    # Booleans serialize to 0/1 for SQLite.
    assert result.params == ("habit", 1)


def test_compile_logical_not():
    result = compile_filter({"NOT": {"status": "deprecated"}})
    assert result.sql.startswith("NOT ")
    assert result.params == ("deprecated",)


def test_compile_rejects_unknown_column():
    with pytest.raises(FilterParseError):
        compile_filter({"random_column": "x"})


def test_compile_rejects_unknown_operator():
    with pytest.raises(FilterParseError):
        compile_filter({"importance": {"approx": 0.5}})


def test_compile_entity_membership_uses_json_substring():
    result = compile_filter({"entities": {"in": ["python", "pytest"]}})
    # JSON-array containment: the encoded value pattern looks like '"python"'.
    assert "LIKE" in result.sql
    assert all('"' in p for p in result.params)


def test_ltm_list_with_filter_returns_only_matching_rows(test_env):
    _ = test_env
    store = memory_store()
    for cat, content, importance in [
        ("preference", "vegetarian-only", 0.9),
        ("preference", "early-riser", 0.4),
        ("habit", "uses pytest", 0.85),
    ]:
        store.ltm_add(
            LongTermMemory(
                memory_id="",
                status="active",
                category=cat,
                content=content,
                content_hash=content_hash(content),
                importance=importance,
            ),
            dedup=False,
        )

    high_priority = store.ltm_list(
        filter={"AND": [{"category": "preference"}, {"importance": {"gte": 0.8}}]},
        limit=50,
    )
    assert len(high_priority) == 1
    assert high_priority[0].content == "vegetarian-only"

    not_preferences = store.ltm_list(
        filter={"NOT": {"category": "preference"}},
        limit=50,
    )
    assert {row.category for row in not_preferences} == {"habit"}
