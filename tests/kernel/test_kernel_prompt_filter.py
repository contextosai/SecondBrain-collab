"""Tests for prompt filter built-ins and chain composition."""

from __future__ import annotations

import pytest

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.items import GuardrailItem, MessageItem, ReasoningItem, UserMessageItem
from brain.kernel.prompt_filter import (
    DropRolesFilter,
    InjectSystemFilter,
    PromptFilterChain,
    RedactPatternFilter,
    TruncateFilter,
)
from brain.kernel.run_context import RunContext


def _ctx() -> RunContext:
    return RunContext(agent_name="t")


def _agent() -> AgentDefinition:
    return AgentDefinition(name="a")


# ---------------------------------------------------------------------------
# TruncateFilter
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_truncate_keeps_tail():
    items = [UserMessageItem(agent_name="u", content=str(i)) for i in range(10)]
    f = TruncateFilter(max_items=3)
    out = await f.apply(_ctx(), _agent(), items)
    assert [it.content for it in out] == ["7", "8", "9"]


@pytest.mark.asyncio
async def test_truncate_preserves_first_n():
    items = [MessageItem(agent_name="a", content="sys", role="system")] + [
        UserMessageItem(agent_name="u", content=str(i)) for i in range(5)
    ]
    f = TruncateFilter(max_items=3, preserve_first=1)
    out = await f.apply(_ctx(), _agent(), items)
    # System message + last 2 user items.
    assert out[0].content == "sys"
    assert [it.content for it in out[1:]] == ["3", "4"]


@pytest.mark.asyncio
async def test_truncate_no_op_when_under_limit():
    items = [UserMessageItem(agent_name="u", content=str(i)) for i in range(3)]
    out = await TruncateFilter(max_items=5).apply(_ctx(), _agent(), items)
    assert len(out) == 3


@pytest.mark.asyncio
async def test_truncate_zero_max_items_keeps_only_preserved_head():
    items = [
        MessageItem(agent_name="a", content="sys", role="system"),
        UserMessageItem(agent_name="u", content="x"),
    ]
    out = await TruncateFilter(max_items=0, preserve_first=1).apply(_ctx(), _agent(), items)
    assert len(out) == 1
    assert out[0].content == "sys"


# ---------------------------------------------------------------------------
# DropRolesFilter
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_drop_roles_removes_specified_kinds():
    items = [
        UserMessageItem(agent_name="u", content="x"),
        ReasoningItem(agent_name="a", content="thinking"),
        GuardrailItem(agent_name="g", guardrail_name="g", stage="input", tripped=False),
        MessageItem(agent_name="a", content="reply"),
    ]
    out = await DropRolesFilter(roles={"reasoning", "guardrail"}).apply(_ctx(), _agent(), items)
    kinds = {it.kind for it in out}
    assert "reasoning" not in kinds and "guardrail" not in kinds
    assert "user_message" in kinds and "message" in kinds


@pytest.mark.asyncio
async def test_drop_roles_empty_set_is_noop():
    items = [UserMessageItem(agent_name="u", content="x")]
    out = await DropRolesFilter().apply(_ctx(), _agent(), items)
    assert out == items


# ---------------------------------------------------------------------------
# InjectSystemFilter
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_inject_system_prepends_literal_string():
    items = [UserMessageItem(agent_name="u", content="x")]
    out = await InjectSystemFilter("hello world").apply(_ctx(), _agent(), items)
    assert isinstance(out[0], MessageItem)
    assert out[0].role == "system"
    assert out[0].content == "hello world"
    assert len(out) == 2


@pytest.mark.asyncio
async def test_inject_system_callable_dynamic_content():
    items = []

    def make(ctx, agent):
        return f"agent={agent.name}"

    out = await InjectSystemFilter(make).apply(_ctx(), _agent(), items)
    assert out[0].content == "agent=a"


@pytest.mark.asyncio
async def test_inject_system_async_callable():
    async def make(ctx, agent):
        return "async system"

    out = await InjectSystemFilter(make).apply(_ctx(), _agent(), [])
    assert out[0].content == "async system"


@pytest.mark.asyncio
async def test_inject_system_replace_existing_strips_prior_systems():
    items = [
        MessageItem(agent_name="a", content="old system", role="system"),
        UserMessageItem(agent_name="u", content="x"),
    ]
    out = await InjectSystemFilter("new system", replace_existing=True).apply(
        _ctx(), _agent(), items
    )
    sys_msgs = [it for it in out if isinstance(it, MessageItem) and it.role == "system"]
    assert len(sys_msgs) == 1
    assert sys_msgs[0].content == "new system"


# ---------------------------------------------------------------------------
# RedactPatternFilter
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_redact_replaces_pattern_in_message_content():
    items = [
        UserMessageItem(agent_name="u", content="my token is sk-12345"),
        MessageItem(agent_name="a", content="ok"),
    ]
    out = await RedactPatternFilter(patterns=[r"sk-\w+"]).apply(_ctx(), _agent(), items)
    assert "[redacted]" in out[0].content
    assert "sk-12345" not in out[0].content
    # Untouched item stays identical.
    assert out[1].content == "ok"


@pytest.mark.asyncio
async def test_redact_does_not_mutate_originals():
    items = [UserMessageItem(agent_name="u", content="sk-secret")]
    original_content = items[0].content
    await RedactPatternFilter(patterns=[r"sk-\w+"]).apply(_ctx(), _agent(), items)
    assert items[0].content == original_content


@pytest.mark.asyncio
async def test_redact_multiple_patterns():
    items = [UserMessageItem(agent_name="u", content="email a@b.com phone 555-1234")]
    out = await RedactPatternFilter(
        patterns=[r"[\w.]+@[\w.]+", r"\d{3}-\d{4}"], replacement="X"
    ).apply(_ctx(), _agent(), items)
    assert "a@b.com" not in out[0].content
    assert "555-1234" not in out[0].content


# ---------------------------------------------------------------------------
# Chain
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chain_applies_filters_in_order():
    items = [UserMessageItem(agent_name="u", content=str(i)) for i in range(5)]
    chain = PromptFilterChain(
        filters=[
            InjectSystemFilter("S"),
            TruncateFilter(max_items=3, preserve_first=1),
        ]
    )
    out = await chain.apply(_ctx(), _agent(), items)
    # System pinned + last two user messages.
    assert out[0].content == "S"
    assert [it.content for it in out[1:]] == ["3", "4"]


@pytest.mark.asyncio
async def test_chain_accepts_plain_callables():
    async def drop_all(ctx, agent, items):
        return []

    out = await PromptFilterChain(filters=[drop_all]).apply(
        _ctx(), _agent(), [UserMessageItem(agent_name="u", content="x")]
    )
    assert out == []


@pytest.mark.asyncio
async def test_chain_rejects_non_list_returns():
    def bad(ctx, agent, items):
        return "not a list"

    with pytest.raises(TypeError, match="expected list"):
        await PromptFilterChain(filters=[bad]).apply(_ctx(), _agent(), [])
