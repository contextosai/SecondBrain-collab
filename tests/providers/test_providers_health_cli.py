"""CLI tests for ``sb providers health``."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.obs import RuntimeObservationStore

pytestmark = [pytest.mark.integration]

runner = CliRunner()


def test_providers_health_reports_stats_from_observations(test_env) -> None:
    _ = test_env
    store = RuntimeObservationStore(get_settings().paths.runtime_db_path)
    store.emit_event(
        surface="chat_repl",
        event_type="turn.completed",
        session_id="provider_health_obs",
        turn_id="turn_openai_ok",
        provider="openai",
        model="gpt-5-mini",
        metrics={"latency_ms": 120},
    )
    store.emit_event(
        surface="chat_repl",
        event_type="turn.failed",
        status="error",
        session_id="provider_health_obs",
        turn_id="turn_openai_failed",
        provider="openai",
        model="gpt-5-mini",
        payload={"error_message": "quota exhausted"},
        metrics={"latency_ms": 240},
    )

    result = runner.invoke(app, ["providers", "health", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["providers"]["openai"]["calls"] == 2
    assert payload["providers"]["openai"]["errors"] == 1
    assert payload["providers"]["openai"]["p50_ms"] == 240
    assert payload["providers"]["openai"]["p95_ms"] == 240


def test_providers_health_reads_recent_failures_from_observations(test_env) -> None:
    _ = test_env
    store = RuntimeObservationStore(get_settings().paths.runtime_db_path)
    store.emit_event(
        surface="chat_repl",
        event_type="turn.failed",
        status="error",
        session_id="provider_health_failure",
        turn_id="turn_failure",
        provider="openai",
        model="gpt-5-mini",
        payload={"error_message": "quota exhausted"},
        metrics={"latency_ms": 87},
    )

    result = runner.invoke(app, ["providers", "health"])

    assert result.exit_code == 0
    assert "Recent failures" in result.stdout
    assert "(openai)" in result.stdout
    assert "quota exhausted" in result.stdout


def test_providers_health_lists_configured_chat_providers_beyond_resilience_subset(
    test_env, monkeypatch
) -> None:
    _ = test_env
    RuntimeObservationStore(get_settings().paths.runtime_db_path)
    settings = get_settings()
    settings.resilience.providers = ["openai"]
    settings.chat.default_provider = "openai"
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-anthropic")
    monkeypatch.setenv("GOOGLE_API_KEY", "sk-gemini")
    monkeypatch.setenv("XAI_API_KEY", "sk-xai")
    os.environ.pop("AWS_ACCESS_KEY_ID", None)
    os.environ.pop("AWS_SECRET_ACCESS_KEY", None)

    result = runner.invoke(app, ["providers", "health", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    providers = payload["providers"]
    assert "openai" in providers
    assert "anthropic" in providers
    assert "gemini" in providers
    assert "xai" in providers


def test_providers_routes_honors_since_filter(test_env) -> None:
    _ = test_env
    store = RuntimeObservationStore(get_settings().paths.runtime_db_path)
    now = datetime.now(timezone.utc)
    store.emit_event(
        surface="chat_repl",
        event_type="turn.completed",
        session_id="provider_routes_old",
        turn_id="turn_old",
        provider="openai",
        model="gpt-5-mini",
        occurred_at=(now - timedelta(hours=2)).isoformat(),
    )
    store.emit_event(
        surface="chat_repl",
        event_type="turn.completed",
        session_id="provider_routes_recent",
        turn_id="turn_recent",
        provider="openai",
        model="gpt-5-mini",
        occurred_at=(now - timedelta(minutes=5)).isoformat(),
    )

    result = runner.invoke(app, ["providers", "routes", "--since", "1", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    session_ids = {row["session_id"] for row in payload["routes"]}
    assert "provider_routes_recent" in session_ids
    assert "provider_routes_old" not in session_ids
