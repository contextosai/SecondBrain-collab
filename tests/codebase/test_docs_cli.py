"""Tests for the auto-gen reference docs CLI (`sb docs ...`)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from brain.cli import docs_cmd

pytestmark = [pytest.mark.integration]

REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# Renderers
# ---------------------------------------------------------------------------


def test_render_cli_reference_groups_by_family(tmp_path: Path) -> None:
    schema = {
        "schema_version": "1.0",
        "commands": [
            {"path": ["sb"], "description": "root", "hidden": False},
            {"path": ["sb", "ask"], "description": "ask family root", "hidden": False},
            {
                "path": ["sb", "ask", "run"],
                "description": "Run an ask query.",
                "arguments": [{"name": "question", "required": True, "help": "the question"}],
                "flags": [{"flags": ["--json"], "help": "Emit JSON.", "is_bool_flag": True}],
                "hidden": False,
            },
            {"path": ["sb", "memory"], "description": "memory family root", "hidden": False},
            {
                "path": ["sb", "memory", "search"],
                "description": "Search memory.",
                "flags": [],
                "arguments": [],
                "hidden": False,
            },
            # Hidden command must be skipped
            {"path": ["sb", "memory", "secret"], "description": "Hidden", "hidden": True},
        ],
    }
    schema_path = tmp_path / "cli_schema.json"
    schema_path.write_text(json.dumps(schema), encoding="utf-8")

    md = docs_cmd.render_cli_reference(schema_path)

    assert "# CLI Reference" in md
    assert "## `sb ask`" in md
    assert "## `sb memory`" in md
    assert "### `sb ask run`" in md
    assert "### `sb memory search`" in md
    # Argument / flag detail is rendered
    assert "`question`" in md
    assert "`--json`" in md
    # Hidden command is skipped
    assert "secret" not in md


def test_render_cli_reference_skips_help_completion_flags(tmp_path: Path) -> None:
    schema = {
        "commands": [
            {"path": ["sb", "x"], "description": "x", "hidden": False},
            {
                "path": ["sb", "x", "do"],
                "description": "Do x.",
                "hidden": False,
                "flags": [
                    {"flags": ["--help"], "help": "Show help.", "is_bool_flag": True},
                    {"flags": ["--install-completion"], "help": "...", "is_bool_flag": True},
                    {"flags": ["--show-completion"], "help": "...", "is_bool_flag": True},
                    {"flags": ["--verbose"], "help": "Be verbose.", "is_bool_flag": True},
                ],
            },
        ],
    }
    schema_path = tmp_path / "schema.json"
    schema_path.write_text(json.dumps(schema), encoding="utf-8")
    md = docs_cmd.render_cli_reference(schema_path)
    assert "--verbose" in md
    assert "--help" not in md
    assert "--install-completion" not in md
    assert "--show-completion" not in md


def test_render_providers_includes_known_provider() -> None:
    md = docs_cmd.render_providers()
    # Anthropic is canonical and stable enough to assert against
    assert "# Providers" in md
    assert "`anthropic`" in md
    assert "`ANTHROPIC_API_KEY`" in md
    # Table header + meaning section
    assert "| Name | Family |" in md
    assert "## Field meanings" in md


def test_render_decisions_lists_namespaces() -> None:
    md = docs_cmd.render_decisions()
    assert "# Decision Namespaces" in md
    # support and travel are stable namespaces
    assert "## `support`" in md
    assert "## `travel`" in md
    # At least one stable key from each
    assert "support.meeting.extract" in md
    assert "travel.intent.classification" in md


# ---------------------------------------------------------------------------
# Determinism — same input must produce byte-equal output
# ---------------------------------------------------------------------------


def test_renderers_are_deterministic() -> None:
    """Each generator must produce byte-equal output across calls — required for `sb docs check`."""
    assert docs_cmd.render_providers() == docs_cmd.render_providers()
    assert docs_cmd.render_decisions() == docs_cmd.render_decisions()


# ---------------------------------------------------------------------------
# CLI integration: --write to disk and `check` drift detection
# ---------------------------------------------------------------------------


@pytest.fixture
def cli_app() -> typer.Typer:
    app = typer.Typer()
    docs_cmd.register(app)
    return app


def test_providers_write_matches_committed(cli_app: typer.Typer) -> None:
    """Sanity: the committed providers.md matches what the live registry produces."""
    expected = docs_cmd.render_providers()
    actual = (REPO_ROOT / "docs" / "reference" / "providers.md").read_text(encoding="utf-8")
    assert actual == expected, (
        "docs/reference/providers.md is out of sync with brain.providers.provider_registry. "
        "Run `make docs-reference`."
    )


def test_decisions_write_matches_committed(cli_app: typer.Typer) -> None:
    """Sanity: the committed decisions.md matches what the live registry produces."""
    expected = docs_cmd.render_decisions()
    actual = (REPO_ROOT / "docs" / "reference" / "decisions.md").read_text(encoding="utf-8")
    assert actual == expected, (
        "docs/reference/decisions.md is out of sync with brain.decisions.namespace. "
        "Run `make docs-reference`."
    )


def test_cli_reference_write_matches_committed() -> None:
    """Sanity: the committed cli.md matches what the live cli_schema.json produces."""
    expected = docs_cmd.render_cli_reference()
    actual = (REPO_ROOT / "docs" / "reference" / "cli.md").read_text(encoding="utf-8")
    assert actual == expected, (
        "docs/reference/cli.md is out of sync with brain/ui_schema/cli_schema.json. "
        "Run `sb ui-schema --write-default && make docs-reference`."
    )


def test_check_command_passes_when_in_sync(cli_app: typer.Typer) -> None:
    runner = CliRunner()
    result = runner.invoke(cli_app, ["check"])
    assert result.exit_code == 0, result.output
    assert "docs check OK" in result.output


def test_check_command_fails_on_drift(
    cli_app: typer.Typer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Force a divergence between renderer output and disk; check must fail."""

    def _fake_render() -> str:
        return "drift\n"

    monkeypatch.setattr(docs_cmd, "render_providers", _fake_render)
    # Reset _REFERENCE_TARGETS so it picks up the patched function
    monkeypatch.setattr(
        docs_cmd,
        "_REFERENCE_TARGETS",
        {
            **docs_cmd._REFERENCE_TARGETS,
            "providers": (docs_cmd._REFERENCE_TARGETS["providers"][0], _fake_render),
        },
    )
    runner = CliRunner()
    result = runner.invoke(cli_app, ["check"])
    assert result.exit_code == 1
    assert "drift" in result.output.lower()


def test_write_creates_target_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`sb docs providers --write` writes to disk."""
    fake_root = tmp_path
    (fake_root / "docs" / "reference").mkdir(parents=True)
    monkeypatch.setattr(docs_cmd, "_repo_root", lambda: fake_root)
    app = typer.Typer()
    docs_cmd.register(app)
    runner = CliRunner()
    result = runner.invoke(app, ["providers", "--write"])
    assert result.exit_code == 0, result.output
    target = fake_root / "docs" / "reference" / "providers.md"
    assert target.is_file()
    assert "# Providers" in target.read_text(encoding="utf-8")
