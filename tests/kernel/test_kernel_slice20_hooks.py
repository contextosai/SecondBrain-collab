"""Slice 20 kernel hook and karma call-id regressions."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from brain.antahkarana.karma.models import KarmaEntry
from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.karma_session import KarmaRecordingHooks
from brain.kernel.lifecycle import HookChain, RunHooks
from brain.kernel.run_context import RunContext
from brain.kernel.runner import ModelReply, ModelToolCall, Runner, RunnerConfig
from brain.kernel.tool import tool


class _Ledger:
    def __init__(self) -> None:
        self.entries: list[KarmaEntry] = []

    def record(self, entry: KarmaEntry) -> None:
        self.entries.append(entry)


@pytest.mark.asyncio
async def test_parallel_same_tool_karma_pairs_args_with_correct_results():
    """Reproduces the audit's exact repro and asserts it no longer mis-pairs."""

    @tool
    async def slow(q: str) -> str:
        # alpha slowest → gamma fastest; on_tool_end fires in completion
        # order (gamma, beta, alpha), but each row must still pair its
        # own args with its own result.
        delays = {"alpha": 0.06, "beta": 0.03, "gamma": 0.01}
        await asyncio.sleep(delays.get(q, 0.0))
        return f"hit:{q}"

    ledger = _Ledger()
    agent = AgentDefinition(name="r", tools=[slow])

    state = {"done": False}

    async def model(ctx, agent, items):
        if state["done"]:
            return ModelReply(content="done")
        state["done"] = True
        return ModelReply(
            tool_calls=[
                ModelToolCall(name="slow", arguments={"q": "alpha"}, call_id="1"),
                ModelToolCall(name="slow", arguments={"q": "beta"}, call_id="2"),
                ModelToolCall(name="slow", arguments={"q": "gamma"}, call_id="3"),
            ],
            finish_reason="tool_calls",
        )

    await Runner.run(
        agent,
        "go",
        model_call_fn=model,
        config=RunnerConfig(hooks=KarmaRecordingHooks(ledger)),
    )

    tools = [e for e in ledger.entries if e.action_type == "tool_call"]
    assert len(tools) == 3

    # Every row's input args must match its own output.
    for e in tools:
        # Extract q from input_summary like "slow({'q': 'alpha'})"
        for label in ("alpha", "beta", "gamma"):
            if label in e.input_summary:
                expected = f"hit:{label}"
                assert expected in e.output_summary, (
                    f"karma row mis-paired: input={e.input_summary!r} "
                    f"output={e.output_summary!r} (expected to contain {expected!r})"
                )
                break


@pytest.mark.asyncio
async def test_hook_call_id_threaded_from_runner():
    """Tool hooks now receive `call_id` as a positional/kw arg."""

    captured_starts: list[tuple] = []
    captured_ends: list[tuple] = []

    class _CapturingHooks(RunHooks):
        async def on_tool_start(self, ctx, agent_name, tool_name, tool_args, call_id=None):
            captured_starts.append((tool_name, call_id, dict(tool_args)))

        async def on_tool_end(self, ctx, agent_name, tool_name, result, call_id=None):
            captured_ends.append((tool_name, call_id, result))

    @tool
    def echo(x: str) -> str:
        return x

    agent = AgentDefinition(name="x", tools=[echo])

    state = {"done": False}

    async def model(ctx, agent, items):
        if state["done"]:
            return ModelReply(content="ok")
        state["done"] = True
        return ModelReply(
            tool_calls=[ModelToolCall(name="echo", arguments={"x": "hi"}, call_id="abc")],
            finish_reason="tool_calls",
        )

    await Runner.run(agent, "go", model_call_fn=model, config=RunnerConfig(hooks=_CapturingHooks()))
    assert captured_starts == [("echo", "abc", {"x": "hi"})]
    assert captured_ends == [("echo", "abc", "hi")]


@pytest.mark.asyncio
async def test_hook_chain_tolerates_truly_legacy_signature():
    """HookChain drops trailing call_id for delegates that don't accept it.

    Repro for round-5 finding: AntahkaranaHooks + PranaBudgetHooks shipped
    with the old 4-arg signature and crashed once the runner started
    passing ``call_id`` positionally. The chain must accept *both* old
    (no call_id) and new (call_id-accepting) overrides without raising.
    """

    fired: list[str] = []

    class _LegacyHooks(RunHooks):
        # Truly legacy: the 5-arg form predating slice 20.
        async def on_tool_start(self, ctx, agent_name, tool_name, tool_args):
            fired.append(f"start:{tool_name}")

        async def on_tool_end(self, ctx, agent_name, tool_name, result):
            fired.append(f"end:{tool_name}")

    class _ModernHooks(RunHooks):
        async def on_tool_start(self, ctx, agent_name, tool_name, tool_args, call_id=None):
            fired.append(f"modern_start:{call_id}")

        async def on_tool_end(self, ctx, agent_name, tool_name, result, call_id=None):
            fired.append(f"modern_end:{call_id}")

    chain = HookChain([_LegacyHooks(), _ModernHooks()])
    ctx = RunContext(agent_name="x")
    await chain.on_tool_start(ctx, "x", "t", {}, "c1")
    await chain.on_tool_end(ctx, "x", "t", "ok", "c1")
    assert fired == ["start:t", "modern_start:c1", "end:t", "modern_end:c1"]


@pytest.mark.asyncio
async def test_production_antahkarana_hooks_survive_call_id():
    """AntahkaranaHooks no longer raises when the runner passes call_id.

    The repro from the round-5 audit:
    ``TypeError: AntahkaranaHooks.on_tool_start() takes 5 positional
    arguments but 6 were given``. After fix, the hook accepts call_id
    and surfaces it in the emitted impulse payload.
    """
    from brain.kernel.antahkarana_bridge import AntahkaranaHooks

    captured: list[dict[str, Any]] = []

    class _SpyStack:
        def send(self, impulse, ctx):
            captured.append(dict(impulse.payload))
            return None

    chain = HookChain([AntahkaranaHooks(stack=_SpyStack(), suppress_errors=False)])
    ctx = RunContext(agent_name="x")
    await chain.on_tool_start(ctx, "x", "t", {"q": "hi"}, "callA")
    await chain.on_tool_end(ctx, "x", "t", "ok", "callA")

    assert len(captured) == 2
    assert captured[0]["call_id"] == "callA"
    assert captured[1]["call_id"] == "callA"


@pytest.mark.asyncio
async def test_production_prana_hooks_survive_call_id():  # test-ok: smoke/integration coverage, see surrounding context
    from brain.kernel.prana_budget import PranaBudgetHooks

    chain = HookChain([PranaBudgetHooks(stack=None, emit_on_each_tool=False)])
    ctx = RunContext(agent_name="x")
    # Must not raise.
    await chain.on_tool_end(ctx, "x", "t", "ok", "callB")


@pytest.mark.asyncio
async def test_hook_chain_threads_call_id():
    """Composed chains forward the call_id to every delegate."""

    seen: list[str | None] = []

    class _A(RunHooks):
        async def on_tool_start(self, ctx, agent_name, tool_name, tool_args, call_id=None):
            seen.append(f"A:{call_id}")

        async def on_tool_end(self, ctx, agent_name, tool_name, result, call_id=None):
            seen.append(f"A_end:{call_id}")

    class _B(RunHooks):
        async def on_tool_start(self, ctx, agent_name, tool_name, tool_args, call_id=None):
            seen.append(f"B:{call_id}")

        async def on_tool_end(self, ctx, agent_name, tool_name, result, call_id=None):
            seen.append(f"B_end:{call_id}")

    chain = HookChain([_A(), _B()])
    await chain.on_tool_start(RunContext(agent_name="t"), "a", "x", {}, "c42")
    await chain.on_tool_end(RunContext(agent_name="t"), "a", "x", "ok", "c42")
    assert seen == ["A:c42", "B:c42", "A_end:c42", "B_end:c42"]
