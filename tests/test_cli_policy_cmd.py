"""CLI tests for ``sb policy {check,check-net,list,validate,explain}``.

Invokes the Typer app directly via :class:`typer.testing.CliRunner` rather
than spawning a subprocess so we get fast, deterministic exit codes and
captured stdout.
"""

from __future__ import annotations

import json
from pathlib import Path

import typer
from typer.testing import CliRunner

from brain.cli import policy_cmd
from brain.kernel.execpolicy import reset_default_policy


def _app() -> typer.Typer:
    """Build a fresh Typer app with the policy commands registered.

    Mirrors the wiring in :mod:`brain.cli.__init__` but avoids importing the
    full CLI (and its 100+ side-effects) for a focused test loop.
    """
    app = typer.Typer(cls=policy_cmd.PolicyAliasGroup)
    policy_cmd.register(app)
    return app


def setup_function(_function) -> None:
    reset_default_policy()


def teardown_function(_function) -> None:
    reset_default_policy()


# ---------------------------------------------------------------------------
# sb policy check
# ---------------------------------------------------------------------------


class TestPolicyCheckCommand:
    def test_check_rm_rf_returns_forbidden(self) -> None:
        runner = CliRunner()
        result = runner.invoke(
            _app(),
            ["check", "shell.exec", "--arg", "command=rm -rf /tmp/foo"],
        )
        assert result.exit_code == 0, result.output
        assert "FORBIDDEN" in result.output

    def test_check_json_output(self) -> None:
        runner = CliRunner()
        result = runner.invoke(
            _app(),
            ["check", "shell.exec", "--arg", "command=rm -rf /tmp/foo", "--json"],
        )
        assert result.exit_code == 0, result.output
        payload = json.loads(result.output)
        assert payload["decision"] == "forbidden"
        assert payload["tool"] == "shell.exec"

    def test_check_benign_tool(self) -> None:
        runner = CliRunner()
        result = runner.invoke(_app(), ["check", "vault.search"])
        assert result.exit_code == 0
        assert "ALLOW" in result.output

    def test_check_invalid_arg_format(self) -> None:
        runner = CliRunner()
        result = runner.invoke(
            _app(),
            ["check", "shell.exec", "--arg", "no_equals_sign"],
        )
        assert result.exit_code != 0


# ---------------------------------------------------------------------------
# sb policy check-net
# ---------------------------------------------------------------------------


class TestPolicyCheckNetCommand:
    def test_anthropic_allowed(self) -> None:
        runner = CliRunner()
        result = runner.invoke(_app(), ["check-net", "api.anthropic.com"])
        assert result.exit_code == 0
        assert "ALLOW" in result.output

    def test_internal_forbidden(self) -> None:
        runner = CliRunner()
        result = runner.invoke(_app(), ["check-net", "something.internal"])
        assert result.exit_code == 0
        assert "FORBIDDEN" in result.output

    def test_check_net_json(self) -> None:
        runner = CliRunner()
        result = runner.invoke(
            _app(),
            ["check-net", "api.anthropic.com", "--json"],
        )
        assert result.exit_code == 0
        payload = json.loads(result.output)
        assert payload["decision"] == "allow"
        assert payload["host"] == "api.anthropic.com"


# ---------------------------------------------------------------------------
# sb policy list
# ---------------------------------------------------------------------------


class TestPolicyListCommand:
    def test_list_renders_tables(self) -> None:
        runner = CliRunner()
        result = runner.invoke(_app(), ["list"])
        assert result.exit_code == 0
        assert "Tool rules" in result.output
        assert "Network rules" in result.output

    def test_list_json_output(self) -> None:
        runner = CliRunner()
        result = runner.invoke(_app(), ["list", "--json"])
        assert result.exit_code == 0
        payload = json.loads(result.output)
        assert isinstance(payload["tool_rules"], list)
        assert isinstance(payload["network_rules"], list)
        assert len(payload["tool_rules"]) > 0


# ---------------------------------------------------------------------------
# sb policy validate
# ---------------------------------------------------------------------------


class TestPolicyValidateCommand:
    def test_default_rules_validates(self) -> None:
        runner = CliRunner()
        result = runner.invoke(_app(), ["validate"])
        assert result.exit_code == 0, result.output
        assert "OK" in result.output

    def test_explicit_path_validates(self, tmp_path: Path) -> None:
        path = tmp_path / "good.rules"
        path.write_text(
            """
tool_rule(
    pattern=("rm", "-rf"),
    decision="forbidden",
    justification="x",
    match=[("rm", "-rf", "/tmp")],
)
""",
            encoding="utf-8",
        )
        runner = CliRunner()
        result = runner.invoke(_app(), ["validate", str(path)])
        assert result.exit_code == 0, result.output
        assert "OK" in result.output

    def test_invalid_file_exits_2(self, tmp_path: Path) -> None:
        path = tmp_path / "bad.rules"
        path.write_text(
            """
tool_rule(
    pattern=("rm", "-rf"),
    decision="forbidden",
    justification="x",
    match=[("ls", "-la")],
)
""",
            encoding="utf-8",
        )
        runner = CliRunner()
        result = runner.invoke(_app(), ["validate", str(path)])
        assert result.exit_code == 2
        assert "match example" in result.output.lower()

    def test_missing_file_exits_2(self, tmp_path: Path) -> None:
        path = tmp_path / "missing.rules"
        runner = CliRunner()
        result = runner.invoke(_app(), ["validate", str(path)])
        assert result.exit_code == 2
        assert "not found" in result.output.lower()


# ---------------------------------------------------------------------------
# sb policy explain
# ---------------------------------------------------------------------------


class TestPolicyExplainCommand:
    def test_explain_produces_json(self) -> None:
        runner = CliRunner()
        result = runner.invoke(
            _app(),
            ["explain", "shell.exec", "--arg", "command=rm -rf /tmp"],
        )
        assert result.exit_code == 0, result.output
        payload = json.loads(result.output)
        assert payload["final_decision"] == "forbidden"
        assert payload["tool_name"] == "shell.exec"
        assert isinstance(payload["tested_rules"], list)
        assert isinstance(payload["matched_rules"], list)

    def test_explain_unmatched_tool_shows_heuristic(self) -> None:
        runner = CliRunner()
        result = runner.invoke(_app(), ["explain", "totally.unknown.tool"])
        assert result.exit_code == 0
        payload = json.loads(result.output)
        assert payload["heuristic"] is not None
