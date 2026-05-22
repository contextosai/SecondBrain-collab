"""CLI coverage for local-agent model profiles and execution preflight."""

from __future__ import annotations

import json

from typer.testing import CliRunner

from brain.cli import app

runner = CliRunner()


def test_providers_local_profiles_json() -> None:
    result = runner.invoke(
        app,
        [
            "providers",
            "local-profiles",
            "--context",
            "4096",
            "--requires-tools",
            "--profile",
            "ollama-qwen3.5-9b-q4",
            "--json",
        ],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert "hardware" in payload
    assert payload["requirement"]["requires_tools"] is True
    assert payload["requirement"]["preferred_profile_id"] == "ollama-qwen3.5-9b-q4"
    assert any(row["profile"]["provider"] == "ollama" for row in payload["profiles"])
    assert {row["status"] for row in payload["profiles"]} <= {
        "fit",
        "degraded",
        "unavailable",
    }


def test_policy_preflight_json_denies_destructive_command(test_env) -> None:
    root = test_env["temp_dir"]
    result = runner.invoke(
        app,
        [
            "policy",
            "preflight",
            "rm -rf /",
            "--root",
            str(root),
            "--cwd",
            str(root),
            "--json",
        ],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    preflight = payload["preflight"]
    assert preflight["status"] == "denied"
    assert preflight["write_intent"] is True
    assert preflight["risk_level"] in {"dangerous", "blocked"}
