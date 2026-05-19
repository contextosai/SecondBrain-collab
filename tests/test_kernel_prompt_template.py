"""Tests for the prompt template engine."""

from __future__ import annotations

import pytest

from brain.kernel.prompt_template import PromptRenderError, PromptTemplate


# ---------------------------------------------------------------------------
# Basic substitution
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_simple_variable_substitution():
    tpl = PromptTemplate("hello {{ name }}")
    assert await tpl.render({"name": "world"}) == "hello world"


@pytest.mark.asyncio
async def test_multiple_variables():
    tpl = PromptTemplate("{{ a }} + {{ b }} = {{ c }}")
    assert await tpl.render({"a": 1, "b": 2, "c": 3}) == "1 + 2 = 3"


@pytest.mark.asyncio
async def test_missing_variable_raises_with_name():
    tpl = PromptTemplate("hello {{ name }}")
    with pytest.raises(PromptRenderError, match="missing variable 'name'"):
        await tpl.render({})


@pytest.mark.asyncio
async def test_whitespace_around_variable_name_tolerated():
    tpl = PromptTemplate("hello {{   name   }}!")
    assert await tpl.render({"name": "x"}) == "hello x!"


@pytest.mark.asyncio
async def test_no_variables_passes_through():
    tpl = PromptTemplate("just text")
    assert await tpl.render({}) == "just text"


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_filter_upper():
    tpl = PromptTemplate("{{ name | upper }}")
    assert await tpl.render({"name": "alice"}) == "ALICE"


@pytest.mark.asyncio
async def test_filter_lower():
    tpl = PromptTemplate("{{ x | lower }}")
    assert await tpl.render({"x": "HELLO"}) == "hello"


@pytest.mark.asyncio
async def test_filter_json():
    tpl = PromptTemplate("{{ data | json }}")
    out = await tpl.render({"data": {"k": 1}})
    assert out == '{"k": 1}'


@pytest.mark.asyncio
async def test_unknown_filter_raises():
    tpl = PromptTemplate("{{ x | nonsense }}")
    with pytest.raises(PromptRenderError, match="unknown filter 'nonsense'"):
        await tpl.render({"x": "y"})


# ---------------------------------------------------------------------------
# Callable values
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_callable_value_invoked_lazily():
    calls = []

    def gen():
        calls.append(1)
        return "lazy"

    tpl = PromptTemplate("{{ x }}")
    assert await tpl.render({"x": gen}) == "lazy"
    assert calls == [1]


@pytest.mark.asyncio
async def test_callable_not_invoked_when_unused():
    """Lazy evaluation: missing-from-template callables shouldn't fire."""
    fired = []

    def gen():
        fired.append(1)
        return "x"

    tpl = PromptTemplate("static text")
    await tpl.render({"unused": gen})
    assert fired == []


@pytest.mark.asyncio
async def test_async_callable_awaited():
    async def gen():
        return "async-val"

    tpl = PromptTemplate("{{ x }}")
    assert await tpl.render({"x": gen}) == "async-val"


# ---------------------------------------------------------------------------
# Dotted variable access
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dotted_dict_access():
    tpl = PromptTemplate("{{ user.name }} ({{ user.age }})")
    assert await tpl.render({"user": {"name": "Ada", "age": 30}}) == "Ada (30)"


@pytest.mark.asyncio
async def test_dotted_attribute_access():
    class User:
        def __init__(self):
            self.name = "Bob"

    tpl = PromptTemplate("{{ u.name }}")
    assert await tpl.render({"u": User()}) == "Bob"


@pytest.mark.asyncio
async def test_dotted_missing_intermediate_raises():
    tpl = PromptTemplate("{{ user.missing }}")
    with pytest.raises(PromptRenderError, match="cannot resolve 'user.missing'"):
        await tpl.render({"user": {}})


# ---------------------------------------------------------------------------
# Partials / includes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_include_partial():
    tpl = PromptTemplate(
        "Header\n{% include footer %}",
        partials={"footer": "the end."},
    )
    out = await tpl.render({})
    assert out == "Header\nthe end."


@pytest.mark.asyncio
async def test_include_partial_with_variables():
    tpl = PromptTemplate(
        "{% include greeting %} world",
        partials={"greeting": "hello {{ name }}"},
    )
    out = await tpl.render({"name": "test"})
    assert out == "hello test world"


@pytest.mark.asyncio
async def test_include_unknown_partial_raises():
    tpl = PromptTemplate("{% include missing %}")
    with pytest.raises(PromptRenderError, match="unknown partial 'missing'"):
        await tpl.render({})


@pytest.mark.asyncio
async def test_include_cycle_detected():
    tpl = PromptTemplate(
        "{% include a %}",
        partials={
            "a": "X{% include b %}",
            "b": "Y{% include a %}",
        },
    )
    with pytest.raises(PromptRenderError, match="cycle"):
        await tpl.render({})


# ---------------------------------------------------------------------------
# Sync facade
# ---------------------------------------------------------------------------


def test_render_sync_works_with_sync_callables():
    tpl = PromptTemplate("hello {{ name }}")
    assert tpl.render_sync({"name": "x"}) == "hello x"


def test_render_sync_rejects_async_value():
    async def gen():
        return "x"

    tpl = PromptTemplate("{{ x }}")
    with pytest.raises(PromptRenderError, match="async"):
        tpl.render_sync({"x": gen})
