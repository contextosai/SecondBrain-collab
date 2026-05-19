"""Tests for the lifecycle-hooks base classes and HookChain."""

from __future__ import annotations

import pytest

from brain.kernel.lifecycle import AgentHooks, HookChain, RunHooks
from brain.kernel.run_context import RunContext


def _ctx() -> RunContext:
    return RunContext(agent_name="t")


class _RecordingHooks(RunHooks):
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []

    async def on_run_start(self, ctx, agent_name, input):
        self.calls.append(("on_run_start", (agent_name, input)))

    async def on_run_end(self, ctx, agent_name, output):
        self.calls.append(("on_run_end", (agent_name, output)))

    async def on_agent_start(self, ctx, agent_name):
        self.calls.append(("on_agent_start", (agent_name,)))

    async def on_agent_end(self, ctx, agent_name, output):
        self.calls.append(("on_agent_end", (agent_name, output)))

    async def on_llm_start(self, ctx, agent_name, system_prompt, input_items):
        self.calls.append(("on_llm_start", (agent_name, system_prompt, tuple(input_items))))

    async def on_llm_end(self, ctx, agent_name, response):
        self.calls.append(("on_llm_end", (agent_name, response)))

    async def on_tool_start(self, ctx, agent_name, tool_name, tool_args, call_id=None):
        self.calls.append(("on_tool_start", (agent_name, tool_name, tool_args)))

    async def on_tool_end(self, ctx, agent_name, tool_name, result, call_id=None):
        self.calls.append(("on_tool_end", (agent_name, tool_name, result)))

    async def on_handoff(self, ctx, from_agent, to_agent):
        self.calls.append(("on_handoff", (from_agent, to_agent)))

    async def on_guardrail_tripped(self, ctx, agent_name, guardrail_name, output_info):
        self.calls.append(("on_guardrail_tripped", (agent_name, guardrail_name, output_info)))


@pytest.mark.asyncio
async def test_run_hooks_defaults_are_noops():  # test-ok: smoke/integration coverage, see surrounding context
    hooks = RunHooks()
    # Defaults should not raise.
    await hooks.on_run_start(_ctx(), "a", "in")
    await hooks.on_agent_end(_ctx(), "a", "out")
    await hooks.on_tool_start(_ctx(), "a", "t", {})


@pytest.mark.asyncio
async def test_agent_hooks_defaults_are_noops():  # test-ok: smoke/integration coverage, see surrounding context
    hooks = AgentHooks()
    await hooks.on_handoff(_ctx(), "a", "b")
    await hooks.on_llm_end(_ctx(), "a", {"x": 1})


@pytest.mark.asyncio
async def test_recording_subclass_captures_events():
    h = _RecordingHooks()
    ctx = _ctx()
    await h.on_run_start(ctx, "agent", "hi")
    await h.on_tool_start(ctx, "agent", "search", {"q": "x"})
    await h.on_tool_end(ctx, "agent", "search", "ok")
    await h.on_run_end(ctx, "agent", "done")
    assert [c[0] for c in h.calls] == [
        "on_run_start",
        "on_tool_start",
        "on_tool_end",
        "on_run_end",
    ]


@pytest.mark.asyncio
async def test_hook_chain_fans_out_in_order():
    a, b = _RecordingHooks(), _RecordingHooks()
    chain = HookChain([a, b])
    ctx = _ctx()
    await chain.on_agent_start(ctx, "agent")
    await chain.on_tool_start(ctx, "agent", "t", {"k": 1})
    assert [c[0] for c in a.calls] == ["on_agent_start", "on_tool_start"]
    assert [c[0] for c in b.calls] == ["on_agent_start", "on_tool_start"]


@pytest.mark.asyncio
async def test_hook_chain_continues_past_failing_delegate():
    class _Boom(RunHooks):
        async def on_tool_start(self, *args, **kwargs):
            raise RuntimeError("boom")

    good = _RecordingHooks()
    chain = HookChain([_Boom(), good])
    with pytest.raises(RuntimeError, match="boom"):
        await chain.on_tool_start(_ctx(), "agent", "t", {})
    # The good hook still ran before the chain re-raised.
    assert good.calls == [("on_tool_start", ("agent", "t", {}))]


@pytest.mark.asyncio
async def test_hook_chain_groups_multiple_errors():
    class _Boom(RunHooks):
        def __init__(self, msg):
            self.msg = msg

        async def on_tool_start(self, *args, **kwargs):
            raise RuntimeError(self.msg)

    chain = HookChain([_Boom("a"), _Boom("b")])
    with pytest.raises(ExceptionGroup) as exc_info:
        await chain.on_tool_start(_ctx(), "x", "t", {})
    msgs = {str(e) for e in exc_info.value.exceptions}
    assert msgs == {"a", "b"}


@pytest.mark.asyncio
async def test_hook_chain_empty_delegates_is_a_noop():
    chain = HookChain([])
    await chain.on_agent_start(_ctx(), "agent")
    await chain.on_handoff(_ctx(), "a", "b")
    assert chain.hooks == ()
