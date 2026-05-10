"""CLI tests for provider model listing command."""

from __future__ import annotations
import pytest

import json

from typer.testing import CliRunner

from brain.cli import app
from brain.providers.model_catalog import ModelCatalog

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _load_json(stdout: str) -> dict:
    return json.loads(stdout.strip())


def test_models_command_json_happy_path(monkeypatch, test_env):
    _ = test_env
    monkeypatch.setattr(
        "brain.cli.tools.list_provider_models",
        lambda provider, **kwargs: ModelCatalog(
            provider=provider,
            models=["gpt-5-mini", "gpt-4.1"],
            source="api",
        ),
    )
    result = runner.invoke(app, ["models", "--provider", "openai", "--json"])
    assert result.exit_code == 0
    payload = _load_json(result.stdout)
    assert payload["provider"] == "openai"
    assert payload["count"] == 2
    assert "gpt-4.1" in payload["models"]


def test_models_command_json_error_exits_nonzero(monkeypatch, test_env):
    _ = test_env
    monkeypatch.setattr(
        "brain.cli.tools.list_provider_models",
        lambda provider, **kwargs: ModelCatalog(
            provider=provider,
            models=[],
            source="api",
            error="api key missing",
        ),
    )
    result = runner.invoke(app, ["models", "--provider", "openai", "--json"])
    assert result.exit_code == 1
    payload = _load_json(result.stdout)
    assert payload["error"] == "api key missing"
