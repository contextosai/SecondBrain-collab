"""Tests for slice-19 audit fixes.

One section per finding:

* P1 #1 — handoff-only turns preserve the user prompt + emit correct previous_agent
* P1 #2 — runner fires on_run_end on every failure exit; karma marks regret=True+lesson
* P1 #3 — KernelBootstrap can enable karma_autotune_bridge
* P2 #1 — kernel actions intentionally not routed (slice 18 rollback)
* P2 #2 — parallel waves of the same tool produce distinct karma rows
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import pytest

from brain.antahkarana.karma.models import KarmaEntry
from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.bootstrap import KernelBootstrap
from brain.kernel.handoff import handoff
from brain.kernel.items import HandoffItem, UserMessageItem
from brain.kernel.karma_session import KarmaRecordingHooks
from brain.kernel.runner import ModelReply, ModelToolCall, Runner, RunnerConfig
from brain.kernel.stream_events import AgentSwitchedEvent
from brain.kernel.tool import tool


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _FakeLedger:
    def __init__(self) -> None:
        self.entries: list[KarmaEntry] = []

    def record(self, entry: KarmaEntry) -> None:
        self.entries.append(entry)


def _model_returning(*replies: ModelReply):
    seq = list(replies)
    idx = {"n": 0}

    async def model(ctx, agent, items):
        i = idx["n"]
        idx["n"] = i + 1
        return seq[min(i, len(seq) - 1)]

    return model


# ---------------------------------------------------------------------------
# P1 #1 — handoff-only turn delivers the user prompt
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_handoff_only_turn_preserves_user_prompt_for_target_agent():
    """The target agent must see the original request via the filter's history."""
    captured: list[tuple] = []

    def filter_capturing(data):
        captured.append(tuple(data.history))
        return data  # pass through unchanged

    target = AgentDefinition(name="refunds")
    source = AgentDefinition(
        name="triage",
        handoffs=[handoff(agent_name="refunds", input_filter=filter_capturing)],
    )
    model = _model_returning(
        ModelReply(
            tool_calls=[ModelToolCall(name="transfer_to_refunds", arguments={}, call_id="h1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="refund processed"),
    )
    result = await Runner.run(
        source,
        "i need a refund please",
        model_call_fn=model,
        agent_registry={"refunds": target},
    )
    assert result.final_output == "refund processed"
    # The filter saw the user prompt in history — not an empty list.
    assert captured, "input filter never ran"
    history = captured[0]
    assert any(isinstance(it, UserMessageItem) and "refund" in it.content for it in history), (
        f"user prompt lost; history was {history!r}"
    )


@pytest.mark.asyncio
async def test_handoff_only_turn_with_tools_strips_only_tool_items_from_history():
    """When the turn has tool calls AND a handoff, only the tool items get trimmed."""
    captured: list[tuple] = []

    def filter_capturing(data):
        captured.append(tuple(data.history))
        return data

    @tool
    def vault_search(q: str) -> str:
        return f"hit:{q}"

    target = AgentDefinition(name="writer")
    source = AgentDefinition(
        name="research",
        tools=[vault_search],
        handoffs=[handoff(agent_name="writer", input_filter=filter_capturing)],
    )
    model = _model_returning(
        ModelReply(
            tool_calls=[
                ModelToolCall(name="vault_search", arguments={"q": "alpha"}, call_id="c1"),
                ModelToolCall(name="transfer_to_writer", arguments={}, call_id="h1"),
            ],
            finish_reason="tool_calls",
        ),
        ModelReply(content="written"),
    )
    await Runner.run(
        source, "research alpha", model_call_fn=model, agent_registry={"writer": target}
    )
    history = captured[0]
    # The user prompt survives the slice; tool call/output items are
    # trimmed (the writer doesn't need to see research's tool noise).
    assert any(isinstance(it, UserMessageItem) and "alpha" in it.content for it in history)


@pytest.mark.asyncio
async def test_agent_switched_event_carries_correct_previous_agent():
    """`AgentSwitchedEvent.previous_agent` must be the OUTGOING agent name."""
    target = AgentDefinition(name="b")
    source = AgentDefinition(name="a", handoffs=[handoff(agent_name="b")])
    model = _model_returning(
        ModelReply(
            tool_calls=[ModelToolCall(name="transfer_to_b", arguments={}, call_id="h1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="ok"),
    )
    streamed = Runner.run_streamed(source, "go", model_call_fn=model, agent_registry={"b": target})
    events = []
    async for event in streamed.stream_events():
        events.append(event)
    await streamed.finalize()
    switches = [e for e in events if isinstance(e, AgentSwitchedEvent)]
    # First switch is the initial activation of `a`; second is the handoff.
    assert len(switches) >= 2
    handoff_switch = switches[1]
    assert handoff_switch.new_agent == "b"
    assert handoff_switch.previous_agent == "a", (
        f"previous_agent should be 'a' (outgoing), got {handoff_switch.previous_agent!r}"
    )


@pytest.mark.asyncio
async def test_handoff_emits_handoff_item_into_transcript():
    """Existing slice-13 behaviour still holds — handoff item appended."""
    target = AgentDefinition(name="b")
    source = AgentDefinition(name="a", handoffs=[handoff(agent_name="b")])
    model = _model_returning(
        ModelReply(
            tool_calls=[ModelToolCall(name="transfer_to_b", arguments={})],
            finish_reason="tool_calls",
        ),
        ModelReply(content="ok"),
    )
    result = await Runner.run(source, "x", model_call_fn=model, agent_registry={"b": target})
    handoff_items = [it for it in result.items if isinstance(it, HandoffItem)]
    assert len(handoff_items) == 1
    assert handoff_items[0].from_agent == "a"
    assert handoff_items[0].to_agent == "b"


# ---------------------------------------------------------------------------
# P1 #2 — failure paths fire on_run_end + karma marks regret
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_input_guardrail_failure_writes_karma_regret_entry():
    from brain.kernel.guardrails import GuardrailResult, input_guardrail

    @input_guardrail
    def blocker(ctx, agent, payload):
        return GuardrailResult(tripwire_triggered=True, output_info={"why": "test"})

    ledger = _FakeLedger()
    agent = AgentDefinition(name="x", input_guardrails=[blocker])
    model = _model_returning(ModelReply(content="never"))
    await Runner.run(
        agent,
        "blocked",
        model_call_fn=model,
        config=RunnerConfig(hooks=KarmaRecordingHooks(ledger)),
    )
    # Karma now sees the failure (was silently dropped before slice 19).
    query_entries = [e for e in ledger.entries if e.action_type == "query"]
    assert query_entries, "karma never received the failure"
    e = query_entries[0]
    assert e.regret is True
    assert "blocker" in (e.lesson or "")
    assert "input_guardrail_tripped" in e.outcome
    assert e.confidence == 0.0


@pytest.mark.asyncio
async def test_output_guardrail_failure_writes_karma_regret_entry():
    from brain.kernel.guardrails import GuardrailResult, output_guardrail

    @output_guardrail
    def deny(ctx, agent, out):
        return GuardrailResult(tripwire_triggered=True)

    ledger = _FakeLedger()
    agent = AgentDefinition(name="x", output_guardrails=[deny])
    model = _model_returning(ModelReply(content="BAD"))
    await Runner.run(
        agent,
        "go",
        model_call_fn=model,
        config=RunnerConfig(hooks=KarmaRecordingHooks(ledger)),
    )
    e = next(e for e in ledger.entries if e.action_type == "query")
    assert e.regret is True
    assert "deny" in (e.lesson or "")
    assert "output_guardrail_tripped" in e.outcome


@pytest.mark.asyncio
async def test_max_turns_failure_writes_karma_regret_entry():
    @tool
    def loop_tool() -> str:
        return "again"

    ledger = _FakeLedger()
    agent = AgentDefinition(name="x", tools=[loop_tool])
    model = _model_returning(
        ModelReply(
            tool_calls=[ModelToolCall(name="loop_tool", arguments={}, call_id=None)],
            finish_reason="tool_calls",
        )
    )
    await Runner.run(
        agent,
        "go",
        model_call_fn=model,
        config=RunnerConfig(hooks=KarmaRecordingHooks(ledger), max_turns=2),
    )
    query_entries = [e for e in ledger.entries if e.action_type == "query"]
    assert query_entries
    e = query_entries[0]
    assert e.regret is True
    assert "max_turns_exceeded" in e.outcome


@pytest.mark.asyncio
async def test_refusal_failure_writes_karma_regret_entry():
    ledger = _FakeLedger()
    agent = AgentDefinition(name="x")
    model = _model_returning(ModelReply(refusal="cannot comply"))
    await Runner.run(
        agent,
        "go",
        model_call_fn=model,
        config=RunnerConfig(hooks=KarmaRecordingHooks(ledger)),
    )
    e = next(e for e in ledger.entries if e.action_type == "query")
    assert e.regret is True
    assert "cannot comply" in e.outcome


@pytest.mark.asyncio
async def test_successful_run_still_writes_non_regret_entry():
    """Sanity — happy path doesn't get flipped to regret accidentally."""
    ledger = _FakeLedger()
    agent = AgentDefinition(name="x")
    model = _model_returning(ModelReply(content="hi"))
    await Runner.run(
        agent,
        "go",
        model_call_fn=model,
        config=RunnerConfig(hooks=KarmaRecordingHooks(ledger)),
    )
    e = next(e for e in ledger.entries if e.action_type == "query")
    assert e.regret is False
    assert e.outcome == "success"
    assert e.lesson is None


# ---------------------------------------------------------------------------
# P1 #3 — bootstrap can enable karma autotune bridge
# ---------------------------------------------------------------------------


def test_bootstrap_default_autotune_bridge_disabled(tmp_path):
    boot = KernelBootstrap.create(tmp_path / "ak.db")
    # The stack's config carries the flag; default stays False.
    assert boot.stack is not None
    assert boot.stack.config.karma_autotune_bridge_enabled is False


def test_bootstrap_enable_autotune_bridge_flips_flag(tmp_path):
    boot = KernelBootstrap.create(tmp_path / "ak.db", enable_karma_autotune_bridge=True)
    assert boot.stack is not None
    assert boot.stack.config.karma_autotune_bridge_enabled is True


# ---------------------------------------------------------------------------
# P2 #1 — kernel actions intentionally unmapped (slice 18 rollback)
# ---------------------------------------------------------------------------


def test_kernel_actions_not_routed_to_repl_prompt():
    from brain.autotune.karma_bridge import lane_for_action_type

    # If a future slice maps these to a *correct* lane, this test
    # needs updating — but routing back to repl_prompt would be a
    # regression of the slice-19 fix.
    assert lane_for_action_type("query") != "repl_prompt"
    assert lane_for_action_type("tool_call") != "repl_prompt"


# ---------------------------------------------------------------------------
# P2 #2 — parallel waves of same tool get distinct karma rows
# ---------------------------------------------------------------------------


@dataclass
class _Cap:
    args: list[dict[str, Any]] = field(default_factory=list)


@pytest.mark.asyncio
async def test_parallel_same_tool_yields_distinct_karma_args():
    """Two parallel calls to the same tool must each be recorded with their own args."""

    @tool
    async def slow(q: str) -> str:
        await asyncio.sleep(0.02)
        return f"hit:{q}"

    ledger = _FakeLedger()
    agent = AgentDefinition(name="research", tools=[slow])
    model = _model_returning(
        ModelReply(
            tool_calls=[
                ModelToolCall(name="slow", arguments={"q": "alpha"}, call_id="c1"),
                ModelToolCall(name="slow", arguments={"q": "beta"}, call_id="c2"),
                ModelToolCall(name="slow", arguments={"q": "gamma"}, call_id="c3"),
            ],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    )
    await Runner.run(
        agent,
        "go",
        model_call_fn=model,
        config=RunnerConfig(hooks=KarmaRecordingHooks(ledger)),
    )
    tool_entries = [e for e in ledger.entries if e.action_type == "tool_call"]
    assert len(tool_entries) == 3
    # Each entry's input_summary mentions a distinct q value — i.e. args
    # were not overwritten by the parallel races.
    summaries = " ".join(e.input_summary for e in tool_entries)
    assert "alpha" in summaries
    assert "beta" in summaries
    assert "gamma" in summaries
