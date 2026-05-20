"""Slice 20 CLI autotune and provider handoff schema regressions."""

from __future__ import annotations

import re
from typing import Any

import pytest
from typer.testing import CliRunner

from brain.cli.agent_cmd import app as agent_app
from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.anthropic_adapter import _handoff_tools_schema
from brain.kernel.handoff import handoff
from brain.kernel.run_context import RunContext
from brain.kernel.runner import ModelReply

# Strips ANSI CSI sequences (colors, styles). On CI runners where Rich detects
# GITHUB_ACTIONS and force-enables terminal mode, the option name "--enable-autotune"
# gets split by per-segment styling into "-" + "-enable" + "-autotune", each wrapped
# in its own \x1b[...m...\x1b[0m. The literal substring then disappears from stdout
# even though the help panel renders it correctly.
_ANSI_CSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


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


def test_run_help_advertises_no_enable_autotune(monkeypatch):
    """Round-5 P3: help surface advertises both --enable / --no-enable forms.

    Two CI-side rendering hazards have bitten this test before, so we defend
    against both:

    1. Width: setting ``env={"COLUMNS": ...}`` on ``CliRunner.invoke`` is not
       enough on every CI runner — Rich's terminal-size detection sometimes
       bypasses ``shutil.get_terminal_size`` when stdout is a captured pipe.
       Patching ``typer.rich_utils.MAX_WIDTH`` forces a known-wide rendering
       so the panel never truncates the option with ``…`` or wraps it.
    2. Styling: under ``GITHUB_ACTIONS`` Typer sets ``FORCE_TERMINAL=True``
       and Rich applies per-segment ANSI styling, which splits
       ``--enable-autotune`` into ``-`` + ``-enable`` + ``-autotune`` each
       wrapped in its own escape sequence. We strip CSI codes before the
       substring check so the assertion matches the rendered text, not the
       styling boundaries.
    """
    import typer.rich_utils as _rich_utils

    monkeypatch.setattr(_rich_utils, "MAX_WIDTH", 1000)

    cli = CliRunner()
    result = cli.invoke(agent_app, ["run", "--help"], env={"COLUMNS": "1000"})
    assert result.exit_code == 0
    plain = _ANSI_CSI_RE.sub("", result.stdout)
    assert "--enable-autotune" in plain
    assert "--no-enable-autotune" in plain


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


def test_chat_help_advertises_no_enable_autotune(monkeypatch):
    """``sb agent chat`` help surface advertises both --enable / --no-enable.

    See ``test_run_help_advertises_no_enable_autotune`` — same Rich
    width-and-styling workaround.
    """
    import typer.rich_utils as _rich_utils

    monkeypatch.setattr(_rich_utils, "MAX_WIDTH", 1000)

    cli = CliRunner()
    result = cli.invoke(agent_app, ["chat", "--help"], env={"COLUMNS": "1000"})
    assert result.exit_code == 0
    plain = _ANSI_CSI_RE.sub("", result.stdout)
    assert "--enable-autotune" in plain
    assert "--no-enable-autotune" in plain
