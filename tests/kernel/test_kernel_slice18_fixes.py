"""Tests for slice-18 audit fixes.

One section per finding:

* P1 — `openai-responses` no longer crashes through `sb agent`
* P2 #1 — chat history actually replays into the runner
* P2 #2 — `sb agent eval --max-turns` reaches `Runner.run`
* Autotune — kernel karma action types route to a known autotune lane
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.items import MessageItem, UserMessageItem
from brain.kernel.runner import ModelReply, ModelToolCall, Runner
from brain.kernel.session import InMemorySession


# ---------------------------------------------------------------------------
# P1 — openai-responses dispatch no longer crashes on bridge kwargs
# ---------------------------------------------------------------------------


@dataclass
class _RecordingProviderResult:
    text: str = "ok"
    tool_calls: list[Any] = field(default_factory=list)
    input_tokens: int = 1
    output_tokens: int = 1
    cache_read_tokens: int = 0
    partial: bool = False


class _NarrowSignatureProvider:
    """Mimics `OpenAIResponsesProvider.generate(...)`'s pre-slice-18 signature.

    Accepts the documented kwargs only — any unknown extra raises
    TypeError. Used to lock in the adapter's defensive call shape.
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def generate(
        self,
        messages,
        tools,
        tool_choice="auto",
        stream=False,
        timeout_s=60,
        **kwargs,
    ):
        # NB: kwargs accepted here only because the real provider was
        # widened in this slice. The test still verifies the adapter
        # *doesn't* pass `thinking_budget_tokens=0` / `response_schema=None`
        # — i.e. those keys are absent from kwargs when the agent didn't
        # set them.
        self.calls.append(
            {
                "tool_choice": tool_choice,
                "timeout_s": timeout_s,
                **kwargs,
            }
        )
        return _RecordingProviderResult()


@pytest.mark.asyncio
async def test_adapter_omits_thinking_budget_when_zero():
    from brain.kernel.anthropic_adapter import make_model_call_fn

    provider = _NarrowSignatureProvider()
    fn = make_model_call_fn(provider)
    await Runner.run(AgentDefinition(name="t"), "hi", model_call_fn=fn)
    call = provider.calls[0]
    # The bridge no longer passes thinking_budget_tokens when it's the default 0.
    assert "thinking_budget_tokens" not in call


@pytest.mark.asyncio
async def test_adapter_omits_response_schema_when_none():
    from brain.kernel.anthropic_adapter import make_model_call_fn

    provider = _NarrowSignatureProvider()
    fn = make_model_call_fn(provider)
    await Runner.run(AgentDefinition(name="t"), "hi", model_call_fn=fn)
    assert "response_schema" not in provider.calls[0]


@pytest.mark.asyncio
async def test_adapter_passes_thinking_budget_when_explicit():
    from brain.kernel.anthropic_adapter import make_model_call_fn

    provider = _NarrowSignatureProvider()
    fn = make_model_call_fn(provider, thinking_budget_tokens=2048)
    await Runner.run(AgentDefinition(name="t"), "hi", model_call_fn=fn)
    assert provider.calls[0]["thinking_budget_tokens"] == 2048


def test_openai_responses_generate_tolerates_unknown_kwargs(
    monkeypatch,
):  # test-ok: smoke/integration coverage, see surrounding context
    """Real provider widened with **kwargs in slice 18 — no TypeError."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    from brain.providers.openai_responses import OpenAIResponsesProvider

    p = OpenAIResponsesProvider(model="gpt-test")
    # Reach into the provider with the kwargs the bridge passes —
    # auth check fires first (no real API key network call expected
    # in this test path), but the kwargs must not raise TypeError.
    try:
        p.generate(messages=[], tools=[], thinking_budget_tokens=0, response_schema=None)
    except TypeError as exc:
        raise AssertionError(f"P1 NOT fixed: {exc}") from exc
    except Exception:
        # Any other error (auth, network, missing client) is fine —
        # we're verifying the kwargs path doesn't blow up.
        pass


# ---------------------------------------------------------------------------
# P2 #1 — session history replays into the runner
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_with_session_replays_prior_items_into_transcript():
    """The agent should see prior turns when a session is attached."""
    session = InMemorySession("s")
    await session.add_items(
        [
            {"role": "user", "content": "earlier user"},
            {"role": "assistant", "content": "earlier assistant"},
        ]
    )

    seen_inputs: list[list[Any]] = []

    async def model(ctx, agent, items):
        seen_inputs.append(list(items))
        return ModelReply(content="ok")

    await Runner.run(
        AgentDefinition(name="echo"),
        "current prompt",
        model_call_fn=model,
        session=session,
    )

    # The model saw: 2 prior session items + 1 current user item = 3.
    items = seen_inputs[0]
    assert len(items) == 3
    assert isinstance(items[0], UserMessageItem) and items[0].content == "earlier user"
    assert isinstance(items[1], MessageItem) and items[1].content == "earlier assistant"
    assert isinstance(items[2], UserMessageItem) and items[2].content == "current prompt"


@pytest.mark.asyncio
async def test_runner_appends_assistant_reply_to_session():
    session = InMemorySession("s")

    async def model(ctx, agent, items):
        return ModelReply(content="hi back")

    await Runner.run(
        AgentDefinition(name="echo"),
        "hello",
        model_call_fn=model,
        session=session,
    )

    items = await session.get_items()
    contents = [it["content"] for it in items]
    assert contents == ["hello", "hi back"]


@pytest.mark.asyncio
async def test_runner_without_session_unchanged():
    """Backwards compatibility — runs without a session see no replay."""

    seen: list[int] = []

    async def model(ctx, agent, items):
        seen.append(len(items))
        return ModelReply(content="ok")

    await Runner.run(AgentDefinition(name="echo"), "hi", model_call_fn=model)
    # Only the current user prompt — same as before slice 18.
    assert seen == [1]


@pytest.mark.asyncio
async def test_runner_skips_unknown_session_roles_safely():
    session = InMemorySession("s")
    # InMemorySession.add_items rejects items without a role, but a
    # caller could store an unknown role. We side-load via the private
    # list to exercise the runner's defensive role check.
    session._items.append({"role": "tool_call", "content": "weird"})

    seen: list[list[Any]] = []

    async def model(ctx, agent, items):
        seen.append(list(items))
        return ModelReply(content="ok")

    await Runner.run(AgentDefinition(name="echo"), "hi", model_call_fn=model, session=session)
    # Unknown role dropped; only the current user prompt arrives.
    items = seen[0]
    assert len(items) == 1
    assert isinstance(items[0], UserMessageItem)


# ---------------------------------------------------------------------------
# P2 #2 — eval --max-turns flows into Runner.run
# ---------------------------------------------------------------------------


def test_eval_cli_threads_max_turns_into_runner(tmp_path, monkeypatch):
    """A loop that exceeds 2 turns should fail when --max-turns=2."""
    import json

    from typer.testing import CliRunner

    from brain.cli.agent_cmd import app

    cli = CliRunner()

    # Agent always emits a tool call → forces another turn each time.
    seq_state = {"i": 0}

    async def loop_model(ctx, agent, items):
        seq_state["i"] += 1
        return ModelReply(
            tool_calls=[ModelToolCall(name="ghost", arguments={}, call_id=f"c{seq_state['i']}")],
            finish_reason="tool_calls",
        )

    monkeypatch.setattr(
        "brain.cli.agent_cmd._build_provider_model_call",
        lambda provider, *, model=None: loop_model,
    )

    agent_yaml = tmp_path / "loop.yaml"
    agent_yaml.write_text("name: loop\n")
    suite_yaml = tmp_path / "suite.yaml"
    suite_yaml.write_text(f"agent: {agent_yaml.name}\ncases:\n  - id: c1\n    input: go\n")

    # --max-turns=2 means at most 2 turns before max_turns_exceeded fires.
    result = cli.invoke(app, ["eval", str(suite_yaml), "--max-turns", "2", "--json"])
    payload = json.loads(result.stdout.strip())
    assert payload["cases"][0]["case_id"] == "c1"
    # The run did NOT loop forever — turn budget actually applied.
    assert seq_state["i"] <= 2, f"runner ran {seq_state['i']} turns, expected ≤2"


# ---------------------------------------------------------------------------
# Autotune — kernel karma actions route to a lane
# ---------------------------------------------------------------------------


def test_kernel_query_action_routes_to_kernel_agent_prompt():
    """Slice 21 added the proper lane.

    Slice 18 wrongly mapped this to ``repl_prompt`` (REPL agent profile
    instead of the kernel YAML that actually failed). Slice 19 rolled
    that back to ``None`` so regrets stayed in karma for human review.
    Slice 21 introduced ``kernel_agent_prompt`` — a lane whose mutator
    edits the ``instructions:`` block of the originating kernel YAML —
    and rewires both action types to it.
    """
    from brain.autotune.karma_bridge import lane_for_action_type

    assert lane_for_action_type("query") == "kernel_agent_prompt"


def test_kernel_tool_call_action_routes_to_kernel_agent_prompt():
    from brain.autotune.karma_bridge import lane_for_action_type

    assert lane_for_action_type("tool_call") == "kernel_agent_prompt"


def test_unknown_action_still_returns_none():
    """Sanity — we didn't accidentally turn the lookup into a default-Any."""
    from brain.autotune.karma_bridge import lane_for_action_type

    assert lane_for_action_type("nonexistent_action") is None
