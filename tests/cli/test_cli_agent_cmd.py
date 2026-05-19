"""Tests for the ``sb agent`` CLI subcommand."""

from __future__ import annotations

import json
import textwrap

from typer.testing import CliRunner

from brain.cli.agent_cmd import app

runner = CliRunner()


# ---------------------------------------------------------------------------
# validate
# ---------------------------------------------------------------------------


def test_validate_ok_returns_zero(tmp_path):
    f = tmp_path / "a.yaml"
    f.write_text(
        textwrap.dedent(
            """
            name: echo
            description: simple echo
            instructions: be brief
            """
        )
    )
    result = runner.invoke(app, ["validate", str(f), "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout.strip())
    assert payload["ok"] is True
    assert payload["name"] == "echo"
    assert payload["has_instructions"] is True
    assert payload["tool_count"] == 0


def test_validate_human_readable_output(tmp_path):
    f = tmp_path / "a.yaml"
    f.write_text("name: pretty\n")
    result = runner.invoke(app, ["validate", str(f)])
    assert result.exit_code == 0
    assert "agent 'pretty' OK" in result.stdout
    assert "tools       : 0" in result.stdout


def test_validate_missing_name_exits_one(tmp_path):
    f = tmp_path / "a.yaml"
    f.write_text("description: missing name\n")
    result = runner.invoke(app, ["validate", str(f), "--json"])
    assert result.exit_code == 1
    payload = json.loads(result.stdout.strip())
    assert payload["ok"] is False
    assert "name" in payload["error"]


def test_validate_unknown_key_exits_one(tmp_path):
    f = tmp_path / "a.yaml"
    f.write_text("name: x\nbogus: 1\n")
    result = runner.invoke(app, ["validate", str(f), "--json"])
    assert result.exit_code == 1


# ---------------------------------------------------------------------------
# show
# ---------------------------------------------------------------------------


def test_show_outputs_json(tmp_path):
    f = tmp_path / "a.yaml"
    f.write_text(
        textwrap.dedent(
            """
            name: detailed
            description: detail
            model: claude-haiku-4-5
            model_settings:
              temperature: 0.42
            metadata:
              team: x
            """
        )
    )
    result = runner.invoke(app, ["show", str(f)])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["name"] == "detailed"
    assert payload["model"] == "claude-haiku-4-5"
    assert payload["model_settings"]["temperature"] == 0.42
    assert payload["metadata"] == {"team": "x"}


# ---------------------------------------------------------------------------
# list-tools
# ---------------------------------------------------------------------------


def test_list_tools_json():
    result = runner.invoke(app, ["list-tools", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout.strip())
    assert "count" in payload
    assert isinstance(payload["tools"], list)


def test_list_tools_invalid_safety_filter():
    result = runner.invoke(app, ["list-tools", "--only-safety", "bogus", "--json"])
    assert result.exit_code == 1
    payload = json.loads(result.stdout.strip())
    assert "invalid --only-safety" in payload["error"]


def test_list_tools_valid_safety_filter():
    """Filtering by a real safety class should succeed even if zero match."""
    result = runner.invoke(app, ["list-tools", "--only-safety", "read_only", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout.strip())
    assert isinstance(payload["tools"], list)


# ---------------------------------------------------------------------------
# run (uses fake provider via monkeypatch)
# ---------------------------------------------------------------------------


def test_run_with_fake_provider(tmp_path, monkeypatch):
    """Stub out the provider lookup so the command runs hermetically."""
    from brain.kernel.runner import ModelReply

    async def fake_model_call(ctx, agent, items):
        return ModelReply(content="hello from fake")

    def fake_factory(provider, *, model=None):
        return fake_model_call

    monkeypatch.setattr("brain.cli.agent_cmd._build_provider_model_call", fake_factory)

    f = tmp_path / "a.yaml"
    f.write_text("name: echo\ninstructions: respond once\n")

    result = runner.invoke(app, ["run", str(f), "ping", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout.strip())
    assert payload["ok"] is True
    assert payload["final_output"] == "hello from fake"
    assert payload["last_agent"] == "echo"


def test_run_provider_lookup_failure_exits(tmp_path, monkeypatch):
    def bad_factory(provider, *, model=None):
        raise ValueError(f"unknown provider {provider!r}")

    monkeypatch.setattr("brain.cli.agent_cmd._build_provider_model_call", bad_factory)

    f = tmp_path / "a.yaml"
    f.write_text("name: echo\n")
    result = runner.invoke(app, ["run", str(f), "ping", "--provider", "ghost", "--json"])
    assert result.exit_code == 1
    payload = json.loads(result.stdout.strip())
    assert "provider 'ghost' unavailable" in payload["error"]


def test_run_text_output_human_readable(tmp_path, monkeypatch):
    from brain.kernel.runner import ModelReply

    async def fake_model_call(ctx, agent, items):
        return ModelReply(content="plain reply")

    def fake_factory(provider, *, model=None):
        return fake_model_call

    monkeypatch.setattr("brain.cli.agent_cmd._build_provider_model_call", fake_factory)

    f = tmp_path / "a.yaml"
    f.write_text("name: echo\n")
    result = runner.invoke(app, ["run", str(f), "ping"])
    assert result.exit_code == 0
    assert "plain reply" in result.stdout


# ---------------------------------------------------------------------------
# Multi-agent YAML support (slice 13)
# ---------------------------------------------------------------------------


def _multi_agent_yaml(path):
    path.write_text(
        textwrap.dedent(
            """
            agents:
              - name: triage
                handoffs:
                  - agent: refunds
              - name: refunds
            entry_point: triage
            metadata:
              team: cs
            """
        )
    )


def test_list_defs_lists_all_agents_and_marks_entry(tmp_path):
    f = tmp_path / "graph.yaml"
    _multi_agent_yaml(f)
    result = runner.invoke(app, ["list-defs", str(f), "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout.strip())
    assert payload["entry_point"] == "triage"
    assert payload["metadata"] == {"team": "cs"}
    names = {row["name"] for row in payload["agents"]}
    assert names == {"triage", "refunds"}
    triage = next(r for r in payload["agents"] if r["name"] == "triage")
    assert triage["is_entry"] is True
    assert triage["handoffs"] == ["refunds"]


def test_list_defs_human_readable_marks_entry(tmp_path):
    f = tmp_path / "graph.yaml"
    _multi_agent_yaml(f)
    result = runner.invoke(app, ["list-defs", str(f)])
    assert result.exit_code == 0
    assert "entry: triage" in result.stdout
    assert "triage" in result.stdout
    assert "refunds" in result.stdout


def test_validate_single_agent_still_works_post_refactor(tmp_path):
    f = tmp_path / "solo.yaml"
    f.write_text("name: solo\n")
    result = runner.invoke(app, ["validate", str(f), "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout.strip())
    assert payload["name"] == "solo"


def test_run_picks_entry_point_from_yaml(tmp_path, monkeypatch):
    from brain.kernel.runner import ModelReply

    async def fake_model_call(ctx, agent, items):
        return ModelReply(content=f"hi from {agent.name}")

    monkeypatch.setattr(
        "brain.cli.agent_cmd._build_provider_model_call",
        lambda provider, *, model=None: fake_model_call,
    )

    f = tmp_path / "graph.yaml"
    _multi_agent_yaml(f)
    result = runner.invoke(app, ["run", str(f), "ping", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout.strip())
    assert payload["final_output"] == "hi from triage"


def test_run_agent_flag_overrides_entry_point(tmp_path, monkeypatch):
    from brain.kernel.runner import ModelReply

    async def fake_model_call(ctx, agent, items):
        return ModelReply(content=f"hi from {agent.name}")

    monkeypatch.setattr(
        "brain.cli.agent_cmd._build_provider_model_call",
        lambda provider, *, model=None: fake_model_call,
    )

    f = tmp_path / "graph.yaml"
    _multi_agent_yaml(f)
    result = runner.invoke(app, ["run", str(f), "ping", "--agent", "refunds", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout.strip())
    assert payload["final_output"] == "hi from refunds"


def test_run_unknown_agent_flag_exits_with_error(tmp_path, monkeypatch):
    from brain.kernel.runner import ModelReply

    async def fake_model_call(ctx, agent, items):
        return ModelReply(content="x")

    monkeypatch.setattr(
        "brain.cli.agent_cmd._build_provider_model_call",
        lambda provider, *, model=None: fake_model_call,
    )

    f = tmp_path / "graph.yaml"
    _multi_agent_yaml(f)
    result = runner.invoke(app, ["run", str(f), "ping", "--agent", "ghost", "--json"])
    assert result.exit_code == 1
    payload = json.loads(result.stdout.strip())
    assert "ghost" in payload["error"]
