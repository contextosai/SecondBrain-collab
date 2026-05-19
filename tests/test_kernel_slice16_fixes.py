"""Tests for slice-16 shippability fixes.

Each test corresponds to one finding from the code-review pivot:

* P1 #1 — `KernelBootstrap.create` populates all 12 antahkarana layers
* P1 #2 — `agent.model_settings` reaches `provider.generate()`
* P2 #3 — `AgentDefinition.hooks` fire in addition to `RunnerConfig.hooks`
* P2 #4 — runner stamps `ctx.metadata["initial_prompt"]` so karma sees it
* P3   — multiple independent tool calls in one turn run in parallel
        (deterministic input-order in the transcript)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.bootstrap import KernelBootstrap
from brain.kernel.lifecycle import RunHooks
from brain.kernel.runner import ModelReply, ModelToolCall, Runner, RunnerConfig
from brain.kernel.tool import tool


# ---------------------------------------------------------------------------
# P1 #1 — bootstrap wires the full stack
# ---------------------------------------------------------------------------


def test_bootstrap_populates_antahkarana_layers(tmp_path):
    boot = KernelBootstrap.create(tmp_path / "ak.db")
    assert boot.stack is not None
    layer_ids = {layer.value for layer in boot.stack.registered_layers}
    # Twelve concrete layers wire by default (sabha is gated by config).
    expected_subset = {
        "indriya",
        "manas",
        "buddhi",
        "chitta",
        "ahamkara",
        "prana",
        "atman",
        "karma",
        "viveka",
        "dhyana",
    }
    assert expected_subset <= layer_ids


def test_bootstrap_with_antahkarana_false_still_yields_shell(tmp_path):
    boot = KernelBootstrap.create(tmp_path / "ak.db", with_antahkarana=False)
    assert boot.stack is None
    assert boot.has_antahkarana is False


# ---------------------------------------------------------------------------
# P1 #2 — model_settings reach provider.generate
# ---------------------------------------------------------------------------


@dataclass
class _FakeResult:
    text: str = "ok"
    tool_calls: list[Any] = field(default_factory=list)
    input_tokens: int = 1
    output_tokens: int = 1
    cache_read_tokens: int = 0
    partial: bool = False


class _RecordingProvider:
    def __init__(self):
        self.last_kwargs: dict[str, Any] = {}

    def generate(self, *, messages, tools, **kwargs):
        self.last_kwargs = dict(kwargs)
        return _FakeResult()


@pytest.mark.asyncio
async def test_agent_model_settings_threaded_to_provider():
    from brain.kernel.anthropic_adapter import make_model_call_fn
    from brain.kernel.model_settings import ModelSettings

    provider = _RecordingProvider()
    agent = AgentDefinition(
        name="x",
        model_settings=ModelSettings(temperature=0.3, max_tokens=500, tool_choice="required"),
    )

    fn = make_model_call_fn(provider)
    result = await Runner.run(agent, "hi", model_call_fn=fn)
    assert result.final_output == "ok"
    # tool_choice override from YAML reaches the provider call.
    assert provider.last_kwargs["tool_choice"] == "required"
    # Remaining knobs ride along as **kwargs.
    assert provider.last_kwargs.get("temperature") == 0.3
    assert provider.last_kwargs.get("max_tokens") == 500


@pytest.mark.asyncio
async def test_empty_model_settings_does_not_break_call():
    from brain.kernel.anthropic_adapter import make_model_call_fn

    provider = _RecordingProvider()
    fn = make_model_call_fn(provider)
    await Runner.run(AgentDefinition(name="x"), "hi", model_call_fn=fn)
    # Default ModelSettings drops every None field via to_dict(drop_none=True).
    # tool_choice falls back to the adapter default.
    assert provider.last_kwargs["tool_choice"] == "auto"


# ---------------------------------------------------------------------------
# P2 #3 — agent hooks fire alongside run hooks
# ---------------------------------------------------------------------------


class _RecordingHooks(RunHooks):
    def __init__(self, tag: str) -> None:
        self.tag = tag
        self.events: list[str] = []

    async def on_run_start(self, ctx, agent_name, input):
        self.events.append(f"{self.tag}:run_start:{agent_name}")

    async def on_run_end(self, ctx, agent_name, output):
        self.events.append(f"{self.tag}:run_end:{agent_name}")

    async def on_agent_start(self, ctx, agent_name):
        self.events.append(f"{self.tag}:agent_start:{agent_name}")


@pytest.mark.asyncio
async def test_agent_hooks_fire_in_addition_to_run_hooks():
    run_hooks = _RecordingHooks("run")
    agent_hooks = _RecordingHooks("agent")
    agent = AgentDefinition(name="solo", hooks=agent_hooks)

    async def model(ctx, agent, items):
        return ModelReply(content="done")

    await Runner.run(
        agent,
        "hi",
        model_call_fn=model,
        config=RunnerConfig(hooks=run_hooks),
    )
    # Both chains saw the same lifecycle events.
    run_kinds = {e.split(":", 1)[1] for e in run_hooks.events}
    agent_kinds = {e.split(":", 1)[1] for e in agent_hooks.events}
    assert "run:run_start:solo" in run_hooks.events
    assert "agent:run_start:solo" in agent_hooks.events
    assert run_kinds == agent_kinds


@pytest.mark.asyncio
async def test_agent_hooks_swap_on_handoff():
    from brain.kernel.handoff import handoff

    triage_hooks = _RecordingHooks("triage")
    refunds_hooks = _RecordingHooks("refunds")
    refunds = AgentDefinition(name="refunds", hooks=refunds_hooks)
    triage = AgentDefinition(
        name="triage",
        hooks=triage_hooks,
        handoffs=[handoff(agent_name="refunds")],
    )

    seq = [
        ModelReply(
            tool_calls=[ModelToolCall(name="transfer_to_refunds", arguments={})],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    ]
    idx = {"n": 0}

    async def model(ctx, agent, items):
        i = idx["n"]
        idx["n"] = i + 1
        return seq[min(i, len(seq) - 1)]

    await Runner.run(triage, "hi", model_call_fn=model, agent_registry={"refunds": refunds})
    # triage_hooks saw the first agent_start; refunds_hooks saw the second.
    assert any("triage" in e for e in triage_hooks.events)
    assert any("refunds" in e for e in refunds_hooks.events)
    # Refunds-only event count is strictly after the handoff — no triage agent_start
    # in refunds_hooks.events.
    assert not any("triage" in e for e in refunds_hooks.events)


@pytest.mark.asyncio
async def test_run_with_only_agent_hooks_no_run_hooks():
    agent_hooks = _RecordingHooks("agent")
    agent = AgentDefinition(name="x", hooks=agent_hooks)

    async def model(ctx, agent, items):
        return ModelReply(content="ok")

    await Runner.run(agent, "hi", model_call_fn=model)
    assert "agent:run_start:x" in agent_hooks.events


# ---------------------------------------------------------------------------
# P2 #4 — initial_prompt stamped onto ctx.metadata
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_stamps_initial_prompt_on_ctx_metadata():
    from brain.kernel.run_context import RunContext

    captured: list[str] = []

    class _Capture(RunHooks):
        async def on_run_start(self, ctx, agent_name, input):
            captured.append(ctx.metadata.get("initial_prompt", "<missing>"))

    async def model(ctx, agent, items):
        return ModelReply(content="ok")

    ctx = RunContext(agent_name="a")
    await Runner.run(
        AgentDefinition(name="a"),
        "find CRISPR papers",
        model_call_fn=model,
        ctx=ctx,
        config=RunnerConfig(hooks=_Capture()),
    )
    assert captured == ["find CRISPR papers"]
    # And it persists on the context for downstream karma recording.
    assert ctx.metadata["initial_prompt"] == "find CRISPR papers"


@pytest.mark.asyncio
async def test_existing_initial_prompt_metadata_not_clobbered():
    from brain.kernel.run_context import RunContext

    ctx = RunContext(agent_name="a")
    ctx.metadata["initial_prompt"] = "preset"

    async def model(ctx, agent, items):
        return ModelReply(content="ok")

    await Runner.run(AgentDefinition(name="a"), "fresh", model_call_fn=model, ctx=ctx)
    assert ctx.metadata["initial_prompt"] == "preset"


# ---------------------------------------------------------------------------
# P3 — wave-parallel tool execution
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_multiple_tool_calls_run_concurrently_within_a_wave():
    import asyncio

    @tool
    async def slow_search(q: str) -> str:
        await asyncio.sleep(0.05)
        return f"hit:{q}"

    agent = AgentDefinition(name="research", tools=[slow_search])
    seq = [
        ModelReply(
            tool_calls=[
                ModelToolCall(name="slow_search", arguments={"q": "alpha"}, call_id="a"),
                ModelToolCall(name="slow_search", arguments={"q": "beta"}, call_id="b"),
                ModelToolCall(name="slow_search", arguments={"q": "gamma"}, call_id="c"),
            ],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    ]
    idx = {"n": 0}

    async def model(ctx, agent, items):
        i = idx["n"]
        idx["n"] = i + 1
        return seq[min(i, len(seq) - 1)]

    started = asyncio.get_event_loop().time()
    result = await Runner.run(agent, "go", model_call_fn=model)
    elapsed = asyncio.get_event_loop().time() - started

    # Three serial calls would be ~0.15s; parallel should finish well under.
    assert elapsed < 0.12, f"expected parallel <0.12s, got {elapsed:.3f}"
    assert result.tool_use.call_count("slow_search") == 3


@pytest.mark.asyncio
async def test_tool_call_items_preserve_input_order_even_when_parallel():
    """Each ToolCallItem precedes its matching ToolOutputItem in input order."""
    import asyncio

    from brain.kernel.items import ToolCallItem, ToolOutputItem

    @tool
    async def slow(q: str) -> str:
        # Make later calls finish *first* to stress-test ordering.
        await asyncio.sleep(0.01 if q == "third" else 0.04)
        return q

    agent = AgentDefinition(name="x", tools=[slow])
    seq = [
        ModelReply(
            tool_calls=[
                ModelToolCall(name="slow", arguments={"q": "first"}, call_id="1"),
                ModelToolCall(name="slow", arguments={"q": "second"}, call_id="2"),
                ModelToolCall(name="slow", arguments={"q": "third"}, call_id="3"),
            ],
            finish_reason="tool_calls",
        ),
        ModelReply(content="ok"),
    ]
    idx = {"n": 0}

    async def model(ctx, agent, items):
        i = idx["n"]
        idx["n"] = i + 1
        return seq[min(i, len(seq) - 1)]

    result = await Runner.run(agent, "go", model_call_fn=model)
    call_items = [it for it in result.items if isinstance(it, ToolCallItem)]
    out_items = [it for it in result.items if isinstance(it, ToolOutputItem)]
    assert [c.call_id for c in call_items] == ["1", "2", "3"]
    assert [o.call_id for o in out_items] == ["1", "2", "3"]
    assert [o.output for o in out_items] == ["first", "second", "third"]


@pytest.mark.asyncio
async def test_single_tool_call_still_works_through_wave_dispatcher():
    @tool
    def add(a: int, b: int) -> int:
        return a + b

    agent = AgentDefinition(name="math", tools=[add])
    seq = [
        ModelReply(
            tool_calls=[ModelToolCall(name="add", arguments={"a": 2, "b": 3}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="5"),
    ]
    idx = {"n": 0}

    async def model(ctx, agent, items):
        i = idx["n"]
        idx["n"] = i + 1
        return seq[min(i, len(seq) - 1)]

    result = await Runner.run(agent, "what is 2+3", model_call_fn=model)
    assert result.final_output == "5"
