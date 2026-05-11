from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_serve_token_status_does_not_create_or_reveal_token(test_env, monkeypatch) -> None:
    monkeypatch.delenv("SB_SERVE_TOKEN", raising=False)

    result = runner.invoke(app, ["serve-token", "status", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["file_exists"] is False
    assert payload["active_source"] == "none"
    assert "token" not in payload
    assert not (test_env["state"] / "serve_auth.json").exists()


def test_serve_token_init_creates_secure_file_without_printing_secret(
    test_env, monkeypatch
) -> None:
    monkeypatch.delenv("SB_SERVE_TOKEN", raising=False)

    result = runner.invoke(app, ["serve-token", "init", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["source"] == "generated"
    assert payload["token_fingerprint"]
    assert "token" not in payload
    assert (test_env["state"] / "serve_auth.json").exists()


def test_serve_token_show_create_prints_scriptable_token(test_env, monkeypatch) -> None:
    monkeypatch.delenv("SB_SERVE_TOKEN", raising=False)

    result = runner.invoke(app, ["serve-token", "show", "--create"])

    assert result.exit_code == 0
    token = result.stdout.strip()
    assert len(token) >= 40
    assert token != "changeme-please"
    assert (test_env["state"] / "serve_auth.json").exists()


def test_serve_token_rotate_changes_file_token(test_env, monkeypatch) -> None:
    monkeypatch.delenv("SB_SERVE_TOKEN", raising=False)

    first = runner.invoke(app, ["serve-token", "show", "--create"]).stdout.strip()
    rotated = runner.invoke(app, ["serve-token", "rotate", "--print-token", "--json"])

    assert rotated.exit_code == 0
    payload = json.loads(rotated.stdout)
    assert payload["token"] != first
    assert payload["token_fingerprint"]


def test_serve_token_env_prints_export_line(test_env, monkeypatch) -> None:
    monkeypatch.delenv("SB_SERVE_TOKEN", raising=False)

    result = runner.invoke(app, ["serve-token", "env"])

    assert result.exit_code == 0
    assert result.stdout.startswith("export SB_SERVE_TOKEN=")
    assert (test_env["state"] / "serve_auth.json").exists()


def test_serve_token_env_replaces_weak_placeholder_env(test_env, monkeypatch) -> None:
    monkeypatch.setenv("SB_SERVE_TOKEN", "changeme-please")

    result = runner.invoke(app, ["serve-token", "env"])

    assert result.exit_code == 0
    assert result.stdout.startswith("export SB_SERVE_TOKEN=")
    assert "changeme-please" not in result.stdout
    assert (test_env["state"] / "serve_auth.json").exists()
