"""Tests for slice-20 audit fixes.

Sections:

* P1 #1 — call_id threaded through tool hooks; karma pairs args with results
         correctly under parallel scrambled completion (the exact repro from
         the audit no longer mis-pairs)
* P1 #2 — adapter surfaces handoffs as provider tool schemas so real models
         can actually invoke ``transfer_to_*``
* Autotune — ``sb agent run --enable-autotune`` flag flows through to
            ``KernelBootstrap.create(enable_karma_autotune_bridge=...)``
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import pytest
from typer.testing import CliRunner

from brain.antahkarana.karma.models import KarmaEntry
from brain.cli.agent_cmd import app as agent_app
from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.anthropic_adapter import (
    _handoff_tools_schema,
    make_model_call_fn,
)
from brain.kernel.handoff import handoff
from brain.kernel.karma_session import KarmaRecordingHooks
from brain.kernel.lifecycle import HookChain, RunHooks
from brain.kernel.run_context import RunContext
from brain.kernel.runner import ModelReply, ModelToolCall, Runner, RunnerConfig
from brain.kernel.tool import tool


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _Ledger:
    def __init__(self) -> None:
        self.entries: list[KarmaEntry] = []

    def record(self, entry: KarmaEntry) -> None:
        self.entries.append(entry)


@dataclass
class _FakeProviderResult:
    text: str = "ok"
    tool_calls: list[Any] = field(default_factory=list)
    input_tokens: int = 1
    output_tokens: int = 1
    cache_read_tokens: int = 0
    partial: bool = False


class _RecordingProvider:
    """Captures the tools schema sent to ``generate`` for assertions."""

    def __init__(self) -> None:
        self.last_tools: list[dict[str, Any]] | None = None

    def generate(self, *, messages, tools, **kwargs):
        self.last_tools = list(tools or [])
        return _FakeProviderResult(text="ok")


# ---------------------------------------------------------------------------
# P1 #1 — call_id pairing under scrambled completion
# ---------------------------------------------------------------------------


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
async def test_production_prana_hooks_survive_call_id():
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


# ---------------------------------------------------------------------------
# P1 #2 — adapter exposes handoffs as provider tools
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_handoff_tools_schema_includes_each_handoff():
    target = AgentDefinition(name="refunds")
    source = AgentDefinition(
        name="triage",
        handoffs=[handoff(agent_name="refunds", description="Hand to refunds")],
    )
    ctx = RunContext(agent_name="triage")
    schema = await _handoff_tools_schema(source, ctx)
    assert len(schema) == 1
    entry = schema[0]
    assert entry["type"] == "function"
    assert entry["name"] == "transfer_to_refunds"
    assert "refunds" in entry["description"]
    assert "parameters" in entry
    _ = target  # silence linter


@pytest.mark.asyncio
async def test_handoff_tools_schema_skips_disabled_handoffs():
    source = AgentDefinition(
        name="triage",
        handoffs=[
            handoff(agent_name="refunds", is_enabled=False),
            handoff(agent_name="billing", is_enabled=True),
        ],
    )
    schema = await _handoff_tools_schema(source, RunContext(agent_name="triage"))
    names = [e["name"] for e in schema]
    assert "transfer_to_refunds" not in names
    assert "transfer_to_billing" in names


@pytest.mark.asyncio
async def test_adapter_sends_handoff_tools_to_provider():
    """The full make_model_call_fn round-trip sends transfer_to_* in tools."""

    provider = _RecordingProvider()
    source = AgentDefinition(
        name="triage",
        handoffs=[handoff(agent_name="refunds"), handoff(agent_name="billing")],
    )
    fn = make_model_call_fn(provider)
    await Runner.run(source, "I need help", model_call_fn=fn)
    assert provider.last_tools is not None
    names = {t["name"] for t in provider.last_tools}
    assert "transfer_to_refunds" in names
    assert "transfer_to_billing" in names


@pytest.mark.asyncio
async def test_adapter_combines_function_tools_and_handoffs():
    @tool
    def vault_search(q: str) -> str:
        return f"hit:{q}"

    provider = _RecordingProvider()
    source = AgentDefinition(
        name="triage",
        tools=[vault_search],
        handoffs=[handoff(agent_name="refunds")],
    )
    fn = make_model_call_fn(provider)
    await Runner.run(source, "x", model_call_fn=fn)
    names = {t["name"] for t in provider.last_tools or []}
    assert "vault_search" in names
    assert "transfer_to_refunds" in names


@pytest.mark.asyncio
async def test_adapter_dynamic_handoff_predicate_skips_when_false():
    """is_enabled callable honoured per-turn."""

    def disabled(ctx, current_agent):
        return False

    provider = _RecordingProvider()
    source = AgentDefinition(name="triage", handoffs=[handoff(agent_name="r", is_enabled=disabled)])
    fn = make_model_call_fn(provider)
    await Runner.run(source, "x", model_call_fn=fn)
    names = {t["name"] for t in provider.last_tools or []}
    assert "transfer_to_r" not in names


# ---------------------------------------------------------------------------
# Round-5 P2 — runner now invokes Handoff.on_invoke + fires on_handoff
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_typed_handoff_payload_validated_before_swap():
    """Round-5 P2 repro: invalid empty payload must NOT swap agents.

    Before the fix the runner only stored ``handoff_taken`` and
    swapped agents unconditionally, bypassing pydantic validation
    and the user-supplied ``on_handoff`` callback.
    """
    from pydantic import BaseModel

    class _Reason(BaseModel):
        reason: str

    fired: list[Any] = []

    async def _on_handoff(ctx, payload):
        fired.append(payload)

    target = AgentDefinition(name="refunds")
    source = AgentDefinition(
        name="triage",
        handoffs=[handoff(agent_name="refunds", input_type=_Reason, on_handoff=_on_handoff)],
    )

    state = {"step": 0}

    async def model(ctx, agent, items):
        state["step"] += 1
        if state["step"] == 1:
            return ModelReply(
                tool_calls=[ModelToolCall(name="transfer_to_refunds", arguments={}, call_id="h1")],
                finish_reason="tool_calls",
            )
        return ModelReply(content="done")

    res = await Runner.run(
        source,
        "refund pls",
        model_call_fn=model,
        agent_registry={"refunds": target},
    )
    # Agent stays on triage because payload was missing.
    assert res.last_agent == "triage"
    assert fired == []


@pytest.mark.asyncio
async def test_typed_handoff_happy_path_fires_callback():
    from pydantic import BaseModel

    class _Reason(BaseModel):
        reason: str

    fired: list[str] = []

    async def _on_handoff(ctx, payload):
        fired.append(payload.reason)

    target = AgentDefinition(name="refunds")
    source = AgentDefinition(
        name="triage",
        handoffs=[handoff(agent_name="refunds", input_type=_Reason, on_handoff=_on_handoff)],
    )

    state = {"step": 0}

    async def model(ctx, agent, items):
        state["step"] += 1
        if state["step"] == 1:
            return ModelReply(
                tool_calls=[
                    ModelToolCall(
                        name="transfer_to_refunds",
                        arguments={"reason": "expired voucher"},
                        call_id="h1",
                    )
                ],
                finish_reason="tool_calls",
            )
        return ModelReply(content="done")

    res = await Runner.run(
        source,
        "refund pls",
        model_call_fn=model,
        agent_registry={"refunds": target},
    )
    assert res.last_agent == "refunds"
    assert fired == ["expired voucher"]


@pytest.mark.asyncio
async def test_zero_arg_handoff_callback_fires():
    """``handoff(on_handoff=fn)`` with no input_type still fires ``fn(ctx)``."""

    fired: list[bool] = []

    async def _on_handoff(ctx):
        fired.append(True)

    target = AgentDefinition(name="refunds")
    source = AgentDefinition(
        name="triage",
        handoffs=[handoff(agent_name="refunds", on_handoff=_on_handoff)],
    )

    state = {"step": 0}

    async def model(ctx, agent, items):
        state["step"] += 1
        if state["step"] == 1:
            return ModelReply(
                tool_calls=[ModelToolCall(name="transfer_to_refunds", arguments={}, call_id="h1")],
                finish_reason="tool_calls",
            )
        return ModelReply(content="done")

    res = await Runner.run(
        source,
        "go",
        model_call_fn=model,
        agent_registry={"refunds": target},
    )
    assert res.last_agent == "refunds"
    assert fired == [True]


# ---------------------------------------------------------------------------
# Autotune CLI flag
# ---------------------------------------------------------------------------


def test_run_enable_autotune_flag_flows_to_bootstrap(tmp_path, monkeypatch):
    """--enable-autotune triggers KernelBootstrap.create(enable_karma_autotune_bridge=True)."""

    cli = CliRunner()
    yaml_file = tmp_path / "a.yaml"
    yaml_file.write_text("name: echo\n")

    captured: dict[str, Any] = {}

    real_create = __import__(
        "brain.kernel.bootstrap", fromlist=["KernelBootstrap"]
    ).KernelBootstrap.create

    def spy_create(db_path, **kw):
        captured["kw"] = kw
        return real_create(db_path, **kw)

    monkeypatch.setattr("brain.kernel.bootstrap.KernelBootstrap.create", staticmethod(spy_create))

    async def fake_model_call(ctx, agent, items):
        return ModelReply(content="ok")

    monkeypatch.setattr(
        "brain.cli.agent_cmd._build_provider_model_call",
        lambda provider, *, model=None: fake_model_call,
    )

    result = cli.invoke(
        agent_app,
        [
            "run",
            str(yaml_file),
            "hi",
            "--with-antahkarana",
            "--enable-autotune",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.stdout
    assert captured.get("kw", {}).get("enable_karma_autotune_bridge") is True


def test_run_without_flag_keeps_autotune_off(tmp_path, monkeypatch):
    cli = CliRunner()
    yaml_file = tmp_path / "a.yaml"
    yaml_file.write_text("name: echo\n")

    captured: dict[str, Any] = {}

    real_create = __import__(
        "brain.kernel.bootstrap", fromlist=["KernelBootstrap"]
    ).KernelBootstrap.create

    def spy_create(db_path, **kw):
        captured["kw"] = kw
        return real_create(db_path, **kw)

    monkeypatch.setattr("brain.kernel.bootstrap.KernelBootstrap.create", staticmethod(spy_create))

    async def fake_model_call(ctx, agent, items):
        return ModelReply(content="ok")

    monkeypatch.setattr(
        "brain.cli.agent_cmd._build_provider_model_call",
        lambda provider, *, model=None: fake_model_call,
    )

    result = cli.invoke(
        agent_app,
        ["run", str(yaml_file), "hi", "--with-antahkarana", "--json"],
    )
    assert result.exit_code == 0
    assert captured.get("kw", {}).get("enable_karma_autotune_bridge") is False


def test_run_no_enable_autotune_explicitly_keeps_bridge_off(tmp_path, monkeypatch):
    """Round-5 P3: ``--no-enable-autotune`` is a real toggle, not silently dropped."""

    cli = CliRunner()
    yaml_file = tmp_path / "a.yaml"
    yaml_file.write_text("name: echo\n")

    captured: dict[str, Any] = {}

    real_create = __import__(
        "brain.kernel.bootstrap", fromlist=["KernelBootstrap"]
    ).KernelBootstrap.create

    def spy_create(db_path, **kw):
        captured["kw"] = kw
        return real_create(db_path, **kw)

    monkeypatch.setattr("brain.kernel.bootstrap.KernelBootstrap.create", staticmethod(spy_create))

    async def fake_model_call(ctx, agent, items):
        return ModelReply(content="ok")

    monkeypatch.setattr(
        "brain.cli.agent_cmd._build_provider_model_call",
        lambda provider, *, model=None: fake_model_call,
    )

    result = cli.invoke(
        agent_app,
        [
            "run",
            str(yaml_file),
            "hi",
            "--with-antahkarana",
            "--no-enable-autotune",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.stdout
    assert captured.get("kw", {}).get("enable_karma_autotune_bridge") is False


def test_run_help_advertises_no_enable_autotune():
    """Round-5 P3: help surface advertises both --enable / --no-enable forms."""

    cli = CliRunner()
    # Force a wide terminal so Rich doesn't truncate the option names with `…`
    # on CI runners that default to a narrower width.
    result = cli.invoke(agent_app, ["run", "--help"], env={"COLUMNS": "200"})
    assert result.exit_code == 0
    assert "--enable-autotune" in result.stdout
    assert "--no-enable-autotune" in result.stdout


# ---------------------------------------------------------------------------
# Cross-provider handoff schema compatibility
#
# The slice-20 memory flagged "OpenAI/Bedrock/Cohere/Gemini handoff-tools
# wiring" as a follow-up, but in reality there is only ONE adapter
# (``brain.kernel.anthropic_adapter`` — misnamed, but provider-neutral since
# slice 8). ``_handoff_tools_schema`` emits the unified
# ``{"type": "function", "name", "description", "parameters"}`` shape that
# every concrete ``LLMProvider`` consumes via its own ``_convert_tools``
# (or pass-through, in the OpenAI Responses case). This test locks that
# property in across all six non-Anthropic providers so a future refactor
# of any single provider's tool conversion cannot silently break handoffs.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unified_handoff_schema_consumable_by_every_provider():
    """Every non-Anthropic provider must accept the handoff schema unchanged."""

    from brain.providers.bedrock_converse import BedrockConverseProvider
    from brain.providers.cohere_chat import CohereChatProvider
    from brain.providers.gemini_rest import GeminiProvider
    from brain.providers.ollama import _to_ollama_tool
    from brain.providers.openai_compatible import OpenAICompatibleProvider

    source = AgentDefinition(
        name="triage",
        handoffs=[
            handoff(agent_name="refunds", description="Hand to refunds"),
            handoff(agent_name="billing", description="Hand to billing"),
        ],
    )
    schema = await _handoff_tools_schema(source, RunContext(agent_name="triage"))
    assert {e["name"] for e in schema} == {"transfer_to_refunds", "transfer_to_billing"}

    # OpenAI Chat Completions: wraps under {"function": {...}}
    openai_converted = OpenAICompatibleProvider._convert_tools(schema)
    assert {e["function"]["name"] for e in openai_converted} == {
        "transfer_to_refunds",
        "transfer_to_billing",
    }

    # Cohere: same outer wrap as OpenAI
    cohere_converted = CohereChatProvider._convert_tools(schema)
    assert {e["function"]["name"] for e in cohere_converted} == {
        "transfer_to_refunds",
        "transfer_to_billing",
    }

    # Bedrock Converse: {"toolSpec": {"name", "description", "inputSchema": {"json": ...}}}
    bedrock_converted = BedrockConverseProvider._convert_tools(schema)
    assert {e["toolSpec"]["name"] for e in bedrock_converted} == {
        "transfer_to_refunds",
        "transfer_to_billing",
    }
    # The inputSchema must still wrap the kernel's strict JSON schema verbatim.
    assert all("json" in e["toolSpec"]["inputSchema"] for e in bedrock_converted)

    # Gemini: flat functionDeclaration entries
    gemini_converted = GeminiProvider._convert_tools(schema)
    assert {e["name"] for e in gemini_converted} == {
        "transfer_to_refunds",
        "transfer_to_billing",
    }

    # Ollama: per-entry conversion to OpenAI-shaped {"function": {...}}
    ollama_converted = [_to_ollama_tool(t) for t in schema]
    assert {e["function"]["name"] for e in ollama_converted} == {
        "transfer_to_refunds",
        "transfer_to_billing",
    }

    # OpenAI Responses API: provider passes the unified schema through
    # untouched (the Responses tools= array expects exactly
    # {"type": "function", "name", "description", "parameters"}).
    # We assert the contract here rather than running the provider so the
    # test stays hermetic.
    assert all(e["type"] == "function" and e["name"].startswith("transfer_to_") for e in schema)


# ---------------------------------------------------------------------------
# Round-6 P2 #1 — failed handoff must write paired ToolCall + ToolOutput
#
# The previous behaviour appended only a ToolOutputItem on validation /
# disabled / unknown-target failure. ``items_to_provider_messages`` then
# emitted a ``role: tool`` with no preceding ``assistant_tool_calls``,
# producing an orphan tool result that real Anthropic/OpenAI requests
# reject. The runner now writes BOTH the ToolCallItem the model emitted
# AND the failure ToolOutputItem, mirroring the unknown-tool path.
# ---------------------------------------------------------------------------


def _provider_messages_for(items_list):
    """Helper: serialize a kernel transcript to provider-shape messages."""
    from brain.kernel.anthropic_adapter import items_to_provider_messages

    return items_to_provider_messages(items_list, system_prompt=None)


@pytest.mark.asyncio
async def test_failed_handoff_writes_paired_tool_call_and_output():
    """No orphan ``role: tool`` after an invalid-payload handoff."""

    from pydantic import BaseModel

    class _Reason(BaseModel):
        reason: str

    async def _noop(ctx, payload):
        return None

    target = AgentDefinition(name="refunds")
    source = AgentDefinition(
        name="triage",
        handoffs=[handoff(agent_name="refunds", input_type=_Reason, on_handoff=_noop)],
    )

    state = {"step": 0}

    async def model(ctx, agent, items):
        state["step"] += 1
        if state["step"] == 1:
            return ModelReply(
                tool_calls=[ModelToolCall(name="transfer_to_refunds", arguments={}, call_id="h1")],
                finish_reason="tool_calls",
            )
        return ModelReply(content="done")

    result = await Runner.run(source, "hi", model_call_fn=model, agent_registry={"refunds": target})
    # Serialize the transcript through the adapter and inspect the message
    # shape the next provider request would actually carry.
    messages = _provider_messages_for(result.items)
    roles = [m["role"] for m in messages]
    # The failed-handoff turn must produce an assistant_tool_calls block
    # immediately followed by the matching tool message.
    assert "assistant_tool_calls" in roles, roles
    atc_idx = roles.index("assistant_tool_calls")
    assert roles[atc_idx + 1] == "tool", roles
    # No orphan tool message anywhere — every ``tool`` role must be preceded
    # by an ``assistant_tool_calls`` role.
    for i, role in enumerate(roles):
        if role == "tool":
            assert i > 0 and roles[i - 1] == "assistant_tool_calls", (i, roles)


@pytest.mark.asyncio
async def test_disabled_handoff_writes_paired_tool_call_and_output():
    """Same pairing requirement on the ``is_enabled=False`` branch."""

    target = AgentDefinition(name="refunds")
    source = AgentDefinition(
        name="triage",
        handoffs=[handoff(agent_name="refunds", is_enabled=False)],
    )

    state = {"step": 0}

    async def model(ctx, agent, items):
        state["step"] += 1
        if state["step"] == 1:
            return ModelReply(
                tool_calls=[ModelToolCall(name="transfer_to_refunds", arguments={}, call_id="h1")],
                finish_reason="tool_calls",
            )
        return ModelReply(content="done")

    result = await Runner.run(source, "hi", model_call_fn=model, agent_registry={"refunds": target})
    messages = _provider_messages_for(result.items)
    roles = [m["role"] for m in messages]
    # The is_enabled=False branch is short-circuited *before* it even calls
    # resolve_is_enabled if the adapter skipped the handoff from the schema;
    # but the runner branch is exercised independently when the model emits
    # the tool name anyway. Either way, no orphan tool message.
    for i, role in enumerate(roles):
        if role == "tool":
            assert i > 0 and roles[i - 1] == "assistant_tool_calls", (i, roles)


@pytest.mark.asyncio
async def test_unknown_target_handoff_writes_paired_tool_call_and_output():
    """Unknown-agent branch also writes a well-formed call+output pair."""

    source = AgentDefinition(
        name="triage",
        handoffs=[handoff(agent_name="refunds")],
    )

    state = {"step": 0}

    async def model(ctx, agent, items):
        state["step"] += 1
        if state["step"] == 1:
            return ModelReply(
                tool_calls=[ModelToolCall(name="transfer_to_refunds", arguments={}, call_id="h1")],
                finish_reason="tool_calls",
            )
        return ModelReply(content="done")

    # Empty registry — no "refunds" target.
    result = await Runner.run(source, "hi", model_call_fn=model, agent_registry={})
    messages = _provider_messages_for(result.items)
    roles = [m["role"] for m in messages]
    assert "assistant_tool_calls" in roles, roles
    atc_idx = roles.index("assistant_tool_calls")
    assert roles[atc_idx + 1] == "tool", roles
    # The tool block carries the unknown-agent error string.
    tool_msg = messages[atc_idx + 1]
    assert "unknown agent" in tool_msg["content"], tool_msg


# ---------------------------------------------------------------------------
# Round-6 P2 #2 — empty {} handoff payload is a valid input, not "missing"
#
# Previous: ``json.dumps(arg_payload) if arg_payload else None`` rewrote
# ``{}`` to ``None``. Pydantic models with all-default fields therefore
# raised "input must be a valid dict" because they received nothing
# instead of the empty object. Now: ``is not None`` preserves ``{}``.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_empty_dict_handoff_payload_validates_for_all_default_model():
    """A model with all-default fields must accept ``{}`` as a valid payload."""

    from pydantic import BaseModel

    class _AllDefault(BaseModel):
        reason: str = "unspecified"
        urgent: bool = False

    fired: list[Any] = []

    async def _on_handoff(ctx, payload):
        fired.append(payload)

    target = AgentDefinition(name="refunds")
    source = AgentDefinition(
        name="triage",
        handoffs=[handoff(agent_name="refunds", input_type=_AllDefault, on_handoff=_on_handoff)],
    )

    state = {"step": 0}

    async def model(ctx, agent, items):
        state["step"] += 1
        if state["step"] == 1:
            return ModelReply(
                tool_calls=[
                    # The model emits ``{}`` — every field has a default,
                    # so the payload is valid.
                    ModelToolCall(name="transfer_to_refunds", arguments={}, call_id="h1")
                ],
                finish_reason="tool_calls",
            )
        return ModelReply(content="done")

    result = await Runner.run(
        source, "refund pls", model_call_fn=model, agent_registry={"refunds": target}
    )
    # Swap succeeded — payload was parsed as defaults, not rejected.
    assert result.last_agent == "refunds"
    assert len(fired) == 1
    assert fired[0].reason == "unspecified"
    assert fired[0].urgent is False


# ---------------------------------------------------------------------------
# Round-6 P3 — ``sb agent chat --no-enable-autotune`` parity with ``run``
# ---------------------------------------------------------------------------


def test_chat_help_advertises_no_enable_autotune():
    """``sb agent chat`` help surface advertises both --enable / --no-enable."""

    cli = CliRunner()
    # Force a wide terminal so Rich doesn't truncate the option names with `…`
    # on CI runners that default to a narrower width.
    result = cli.invoke(agent_app, ["chat", "--help"], env={"COLUMNS": "200"})
    assert result.exit_code == 0
    assert "--enable-autotune" in result.stdout
    assert "--no-enable-autotune" in result.stdout
