"""Runner emits envelope-wrapped items at every lifecycle transition (Wave 2).

These tests assert the *audit-log* contract: when a session is attached
every state transition in the runner shows up as an EnvelopedItem with
the correct ``source`` and the run's ``trace_id`` stamped on it. The
in-memory transcript and the model-visible message stream stay byte-
for-byte unchanged from before Wave 2; the difference is the typed
audit row trail behind it.

Why we test the source: a typo in ``source`` lies to auditors silently.
A typed-item replay that's missing the run-start TurnContext/AgentMetadata
pair loses provenance for everything that follows. So each test pins
down both *that* the item is there and *who* claims to have written it.
"""

from __future__ import annotations

import asyncio

import pytest

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.event_envelope import VALID_SOURCES
from brain.kernel.handoff import handoff
from brain.kernel.item_applier import default_metadata_appliers
from brain.kernel.items import (
    AgentMetadataItem,
    ErrorItem,
    MessageItem,
    ToolCallItem,
    ToolOutputItem,
    TurnContextItem,
    UserMessageItem,
)
from brain.kernel.run_context import RunContext
from brain.kernel.runner import (
    ModelReply,
    ModelToolCall,
    Runner,
    RunnerConfig,
)
from brain.kernel.session import InMemorySession
from brain.kernel.tool import tool
from brain.kernel.usage import Usage


def _model_returns(*replies: ModelReply):
    seq = list(replies)
    idx = {"n": 0}

    async def fn(ctx, agent, items):
        i = idx["n"]
        idx["n"] = i + 1
        return seq[min(i, len(seq) - 1)]

    return fn


async def _enveloped(session: InMemorySession):
    return await session.get_enveloped()


# ---------------------------------------------------------------------------
# Run-start emissions
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_start_emits_turn_context_then_agent_metadata():
    """First two emissions are always TurnContext then AgentMetadata."""
    agent = AgentDefinition(name="echo", instructions="hi")
    session = InMemorySession("s1")
    model = _model_returns(ModelReply(content="ok"))
    await Runner.run(agent, "go", model_call_fn=model, session=session)

    enveloped = await _enveloped(session)
    assert isinstance(enveloped[0].item, TurnContextItem)
    assert isinstance(enveloped[1].item, AgentMetadataItem)
    assert enveloped[0].envelope.source == "runner"
    assert enveloped[1].envelope.source == "runner"


@pytest.mark.asyncio
async def test_run_start_emits_agent_identity_with_tools_and_handoffs():
    """AgentMetadataItem snapshots the active agent's tool + handoff names."""

    @tool
    def adder(a: int, b: int) -> int:
        """add."""
        return a + b

    other = AgentDefinition(name="other", instructions="other")
    agent = AgentDefinition(
        name="parent",
        instructions="parent",
        tools=[adder],
        handoffs=[handoff("other")],
    )
    session = InMemorySession("s2")
    model = _model_returns(ModelReply(content="done"))
    await Runner.run(
        agent,
        "x",
        model_call_fn=model,
        session=session,
        agent_registry={"other": other},
    )
    enveloped = await _enveloped(session)
    meta = next(env.item for env in enveloped if isinstance(env.item, AgentMetadataItem))
    assert meta.tools == ["adder"]
    assert meta.handoffs == ["other"]
    assert meta.agent_instructions == "parent"


# ---------------------------------------------------------------------------
# Per-turn / per-transition emissions
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_per_turn_turn_context_not_re_emitted_when_unchanged():
    """Repeated identical turns must NOT spam TurnContext rows."""
    agent = AgentDefinition(name="a", instructions="x")
    session = InMemorySession("s3")
    # Two turns with the same loadout (no handoff, no model change).
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="nope", arguments={}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    )
    await Runner.run(agent, "go", model_call_fn=model, session=session)
    enveloped = await _enveloped(session)
    turn_contexts = [env for env in enveloped if isinstance(env.item, TurnContextItem)]
    # Exactly one — the run-start one — since the model/safety/budget
    # never changed between the two turns.
    assert len(turn_contexts) == 1


@pytest.mark.asyncio
async def test_tool_call_emits_paired_call_and_output_items():
    @tool
    def echo(s: str) -> str:
        """echo."""
        return s.upper()

    agent = AgentDefinition(name="a", tools=[echo])
    session = InMemorySession("s4")
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="echo", arguments={"s": "hi"}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    )
    await Runner.run(agent, "go", model_call_fn=model, session=session)
    enveloped = await _enveloped(session)
    calls = [env for env in enveloped if isinstance(env.item, ToolCallItem)]
    outs = [env for env in enveloped if isinstance(env.item, ToolOutputItem)]
    assert len(calls) == 1
    assert len(outs) == 1
    # Both halves of the pair carry the same call_id.
    assert calls[0].item.call_id == outs[0].item.call_id == "c1"
    # Both halves are tagged source="runner".
    assert calls[0].envelope.source == "runner"
    assert outs[0].envelope.source == "runner"


@pytest.mark.asyncio
async def test_tool_call_stamps_call_id_when_model_omits_it():
    """If the model sends ToolCallItem.call_id=None we mint one."""

    @tool
    def noop() -> str:
        """noop."""
        return "ok"

    agent = AgentDefinition(name="a", tools=[noop])
    session = InMemorySession("s5")
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="noop", arguments={}, call_id=None)],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    )
    await Runner.run(agent, "go", model_call_fn=model, session=session)
    enveloped = await _enveloped(session)
    call = next(env.item for env in enveloped if isinstance(env.item, ToolCallItem))
    out = next(env.item for env in enveloped if isinstance(env.item, ToolOutputItem))
    assert call.call_id is not None and call.call_id == out.call_id


# ---------------------------------------------------------------------------
# Trace + envelope invariants
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_trace_id_propagates_from_run_context_into_envelopes():
    ctx = RunContext(agent_name="a", trace_id="trace-XYZ-789")
    agent = AgentDefinition(name="a", instructions="x")
    session = InMemorySession("s6")
    model = _model_returns(ModelReply(content="ok"))
    await Runner.run(agent, "go", model_call_fn=model, session=session, ctx=ctx)
    enveloped = await _enveloped(session)
    assert enveloped
    for env in enveloped:
        assert env.envelope.trace_id == "trace-XYZ-789"
        assert env.envelope.run_id == ctx.run_id
        assert env.envelope.source in VALID_SOURCES


@pytest.mark.asyncio
async def test_envelope_seqs_are_monotonic_per_session():
    agent = AgentDefinition(name="a", instructions="x")
    session = InMemorySession("s7")
    model = _model_returns(ModelReply(content="ok"))
    await Runner.run(agent, "go", model_call_fn=model, session=session)
    enveloped = await _enveloped(session)
    seqs = [env.envelope.seq for env in enveloped]
    assert seqs == sorted(seqs)
    assert len(set(seqs)) == len(seqs)  # strict monotonicity, no dupes


# ---------------------------------------------------------------------------
# Failure / error emissions
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_max_turns_failure_emits_error_item_with_budget_exhausted():
    """Max-turns is a budget failure, not a generic error."""
    agent = AgentDefinition(name="a", instructions="x")
    session = InMemorySession("s8")
    # The model keeps requesting tool calls so the loop never finishes.
    looping = ModelReply(
        tool_calls=[ModelToolCall(name="x", arguments={}, call_id=f"c{1}")],
        finish_reason="tool_calls",
    )
    model = _model_returns(looping, looping, looping)
    await Runner.run(
        agent, "go", model_call_fn=model, session=session, config=RunnerConfig(max_turns=2)
    )
    enveloped = await _enveloped(session)
    errors = [env.item for env in enveloped if isinstance(env.item, ErrorItem)]
    assert len(errors) == 1
    assert errors[0].error_kind == "budget_exhausted"
    assert errors[0].message == "max_turns_exceeded"


@pytest.mark.asyncio
async def test_refusal_emits_error_item_with_refusal_kind():
    agent = AgentDefinition(name="a", instructions="x")
    session = InMemorySession("s9")
    model = _model_returns(ModelReply(refusal="cannot help with that"))
    await Runner.run(agent, "go", model_call_fn=model, session=session)
    enveloped = await _enveloped(session)
    errors = [env.item for env in enveloped if isinstance(env.item, ErrorItem)]
    assert any(e.error_kind == "refusal" for e in errors)


# ---------------------------------------------------------------------------
# Derived state replay
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_derived_state_recovers_tool_call_count_and_current_agent():
    @tool
    def t1() -> str:
        """t1."""
        return "1"

    @tool
    def t2() -> str:
        """t2."""
        return "2"

    agent = AgentDefinition(name="a", instructions="x", tools=[t1, t2])
    session = InMemorySession("s10")
    model = _model_returns(
        ModelReply(
            tool_calls=[
                ModelToolCall(name="t1", arguments={}, call_id="a1"),
                ModelToolCall(name="t2", arguments={}, call_id="a2"),
            ],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    )
    await Runner.run(agent, "go", model_call_fn=model, session=session)

    state = await session.derived_state(default_metadata_appliers())
    assert state["current_agent"] == "a"
    assert state["tool_call_count"] == 2
    assert set(state["tools_invoked"]) == {"t1", "t2"}


@pytest.mark.asyncio
async def test_runner_with_no_session_emits_nothing_extra():
    """Sink no-ops cleanly when session is absent — no exception path."""
    agent = AgentDefinition(name="a", instructions="x")
    model = _model_returns(ModelReply(content="ok"))
    # If the sink had any latent error, this would raise.
    result = await Runner.run(agent, "go", model_call_fn=model, session=None)
    assert result.final_output == "ok"


@pytest.mark.asyncio
async def test_unknown_tool_emits_tool_call_item_for_audit():
    """Unknown-tool synthetic pair still goes through the audit log."""
    agent = AgentDefinition(name="a", tools=[])
    session = InMemorySession("s11")
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="ghost", arguments={}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    )
    await Runner.run(agent, "go", model_call_fn=model, session=session)
    enveloped = await _enveloped(session)
    calls = [env for env in enveloped if isinstance(env.item, ToolCallItem)]
    assert any(call.item.tool_name == "ghost" for call in calls)


@pytest.mark.asyncio
async def test_concurrent_tool_emissions_dont_collide_on_seq():
    """Wave dispatch runs tools concurrently; seqs must still be unique."""

    @tool
    async def slow(n: int) -> int:
        """slow."""
        await asyncio.sleep(0.005)
        return n

    agent = AgentDefinition(name="a", tools=[slow])
    session = InMemorySession("s12")
    model = _model_returns(
        ModelReply(
            tool_calls=[
                ModelToolCall(name="slow", arguments={"n": 1}, call_id="c1"),
                ModelToolCall(name="slow", arguments={"n": 2}, call_id="c2"),
                ModelToolCall(name="slow", arguments={"n": 3}, call_id="c3"),
            ],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    )
    await Runner.run(agent, "go", model_call_fn=model, session=session)
    enveloped = await _enveloped(session)
    seqs = [env.envelope.seq for env in enveloped]
    assert len(seqs) == len(set(seqs)), f"seq collision: {seqs}"


@pytest.mark.asyncio
async def test_legacy_user_assistant_messages_remain_in_get_items():
    """Wave 2 emissions must not break the legacy ``get_items`` view."""
    agent = AgentDefinition(name="a", instructions="x")
    session = InMemorySession("s13")
    model = _model_returns(ModelReply(content="reply"))
    await Runner.run(agent, "user prompt", model_call_fn=model, session=session)
    items = await session.get_items()
    # The legacy view filters typed-bookkeeping rows out, so only the
    # human-facing role lines remain.
    assert any(it["role"] == "user" and it["content"] == "user prompt" for it in items)
    assert any(it["role"] == "assistant" and it["content"] == "reply" for it in items)


@pytest.mark.asyncio
async def test_three_turn_run_emits_expected_sequence_of_kinds():
    """Pin the kind ordering across a typical multi-turn shape."""

    @tool
    def one() -> str:
        """one."""
        return "1"

    agent = AgentDefinition(name="a", instructions="x", tools=[one])
    session = InMemorySession("s14")
    # Turn 1: model emits a tool call.
    # Turn 2: model emits another tool call.
    # Turn 3: model returns final content.
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="one", arguments={}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(
            tool_calls=[ModelToolCall(name="one", arguments={}, call_id="c2")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    )
    await Runner.run(agent, "go", model_call_fn=model, session=session)
    kinds = [type(env.item).__name__ for env in await _enveloped(session)]
    # Run-start pair, then two tool call/output pairs in order.
    assert kinds[0] == "TurnContextItem"
    assert kinds[1] == "AgentMetadataItem"
    # First tool round
    assert kinds[2:4] == ["ToolCallItem", "ToolOutputItem"]
    # Second tool round
    assert kinds[4:6] == ["ToolCallItem", "ToolOutputItem"]


@pytest.mark.asyncio
async def test_usage_field_unaffected_by_emission():
    """The audit emissions must not change the user-visible result fields."""
    agent = AgentDefinition(name="a", instructions="x")
    session = InMemorySession("s15")
    model = _model_returns(
        ModelReply(content="reply", usage=Usage.from_call(input_tokens=10, output_tokens=5))
    )
    result = await Runner.run(agent, "go", model_call_fn=model, session=session)
    assert result.usage.total_tokens == 15
    # And that the audit rows landed.
    enveloped = await _enveloped(session)
    assert len(enveloped) >= 2  # at least the run-start pair


@pytest.mark.asyncio
async def test_run_id_on_envelope_matches_run_context():
    ctx = RunContext(agent_name="a", run_id="explicit-run-id")
    agent = AgentDefinition(name="a", instructions="x")
    session = InMemorySession("s16")
    model = _model_returns(ModelReply(content="ok"))
    await Runner.run(agent, "go", model_call_fn=model, session=session, ctx=ctx)
    for env in await _enveloped(session):
        assert env.envelope.run_id == "explicit-run-id"


@pytest.mark.asyncio
async def test_message_item_round_trip_through_session_legacy_view():
    """Sanity: a final-content turn still produces the right MessageItem."""
    agent = AgentDefinition(name="a", instructions="x")
    session = InMemorySession("s17")
    model = _model_returns(ModelReply(content="final answer"))
    result = await Runner.run(agent, "go", model_call_fn=model, session=session)
    final = [it for it in result.items if isinstance(it, MessageItem)]
    assert any(m.content == "final answer" for m in final)
    user = [it for it in result.items if isinstance(it, UserMessageItem)]
    assert any(u.content == "go" for u in user)
