"""Tests for the ``sb agent eval`` CLI subcommand."""

from __future__ import annotations

import json
import textwrap

from typer.testing import CliRunner

from brain.cli.agent_cmd import app

runner = CliRunner()


def _write_agent(tmp_path, *, name="echo"):
    f = tmp_path / f"{name}.yaml"
    f.write_text(f"name: {name}\ninstructions: be brief\n")
    return f


def _write_suite(tmp_path, agent_path, cases_block):
    f = tmp_path / "suite.yaml"
    f.write_text(
        textwrap.dedent(
            f"""
            agent: {agent_path.name}
            cases:
{cases_block}
            """
        )
    )
    return f


def _patch_provider(monkeypatch, *, reply_text=None, error=None):
    from brain.kernel.runner import ModelReply

    async def fake_model_call(ctx, agent, items):
        if error is not None:
            return ModelReply(refusal=error)
        return ModelReply(content=reply_text or f"hi from {agent.name}")

    monkeypatch.setattr(
        "brain.cli.agent_cmd._build_provider_model_call",
        lambda provider, *, model=None: fake_model_call,
    )


def test_eval_all_pass(tmp_path, monkeypatch):
    _patch_provider(monkeypatch, reply_text="hello world")
    agent = _write_agent(tmp_path)
    suite = _write_suite(
        tmp_path,
        agent,
        textwrap.indent(
            textwrap.dedent(
                """
                - id: must_say_world
                  input: hi
                  matchers:
                    - kind: contains
                      text: world
                """
            ),
            " " * 14,
        ),
    )
    result = runner.invoke(app, ["eval", str(suite), "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout.strip())
    assert payload["ok"] is True
    assert payload["passed"] == 1
    assert payload["failed"] == 0


def test_eval_failed_exits_two(tmp_path, monkeypatch):
    _patch_provider(monkeypatch, reply_text="hello world")
    agent = _write_agent(tmp_path)
    suite = _write_suite(
        tmp_path,
        agent,
        textwrap.indent(
            textwrap.dedent(
                """
                - id: needs_missing
                  input: hi
                  matchers:
                    - kind: contains
                      text: WONT_FIND
                """
            ),
            " " * 14,
        ),
    )
    result = runner.invoke(app, ["eval", str(suite), "--json"])
    assert result.exit_code == 2
    payload = json.loads(result.stdout.strip())
    assert payload["ok"] is False
    assert payload["failed"] == 1


def test_eval_human_readable_output(tmp_path, monkeypatch):
    _patch_provider(monkeypatch, reply_text="hello world")
    agent = _write_agent(tmp_path)
    suite = _write_suite(
        tmp_path,
        agent,
        textwrap.indent(
            textwrap.dedent(
                """
                - id: passes
                  input: hi
                  matchers:
                    - kind: contains
                      text: world
                """
            ),
            " " * 14,
        ),
    )
    result = runner.invoke(app, ["eval", str(suite)])
    assert result.exit_code == 0
    assert "PASS" in result.stdout
    assert "passes" in result.stdout


def test_eval_agent_file_override(tmp_path, monkeypatch):
    _patch_provider(monkeypatch, reply_text="override answer")
    agent_a = _write_agent(tmp_path, name="agent_a")
    agent_b = _write_agent(tmp_path, name="agent_b")
    # Suite points at agent_a, but --agent-file overrides to agent_b.
    suite = _write_suite(
        tmp_path,
        agent_a,
        textwrap.indent(
            textwrap.dedent(
                """
                - id: any
                  input: hi
                """
            ),
            " " * 14,
        ),
    )
    result = runner.invoke(app, ["eval", str(suite), "--agent-file", str(agent_b), "--json"])
    assert result.exit_code == 0


def test_eval_missing_agent_field_errors(tmp_path, monkeypatch):
    _patch_provider(monkeypatch)
    # Suite with no agent: field and no --agent-file.
    suite = tmp_path / "no_agent.yaml"
    suite.write_text(
        textwrap.dedent(
            """
            cases:
              - input: hi
            """
        )
    )
    result = runner.invoke(app, ["eval", str(suite), "--json"])
    assert result.exit_code == 1
    payload = json.loads(result.stdout.strip())
    assert "no agent file" in payload["error"]


def test_eval_invalid_suite_errors(tmp_path):
    suite = tmp_path / "bad.yaml"
    suite.write_text("cases: []\n")
    result = runner.invoke(app, ["eval", str(suite), "--json"])
    assert result.exit_code == 1
    payload = json.loads(result.stdout.strip())
    assert "suite load failed" in payload["error"]


def test_eval_fail_fast_stops_after_first_failure(tmp_path, monkeypatch):
    _patch_provider(monkeypatch, reply_text="x")
    agent = _write_agent(tmp_path)
    suite = _write_suite(
        tmp_path,
        agent,
        textwrap.indent(
            textwrap.dedent(
                """
                - id: c1
                  input: hi
                  matchers:
                    - kind: contains
                      text: WONT
                - id: c2
                  input: hi
                  matchers:
                    - kind: contains
                      text: WONT
                """
            ),
            " " * 14,
        ),
    )
    result = runner.invoke(app, ["eval", str(suite), "--fail-fast", "--json"])
    assert result.exit_code == 2
    payload = json.loads(result.stdout.strip())
    assert payload["total"] == 1  # only c1 ran
