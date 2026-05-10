"""Tests for ADK search sync/async compatibility helpers."""

from __future__ import annotations

from pathlib import Path

import brain.config as config

from brain.web.adk_search import ADKSearchClient, _safe_json_dumps


async def _async_value() -> dict[str, str]:
    return {"ok": "yes"}


async def _async_events():
    for idx in range(3):
        yield {"event": idx}


async def _async_events_then_error():
    yield {"event": 0}
    raise ValueError("boom")


def _sync_events_then_error():
    yield {"event": 0}
    raise ValueError("boom")


def test_resolve_maybe_awaitable_handles_coroutine():
    value = ADKSearchClient._resolve_maybe_awaitable(_async_value())
    assert value == {"ok": "yes"}


def test_collect_events_handles_sync_iterable():
    events = ADKSearchClient._collect_events(iter([1, 2, 3]))
    assert events == [1, 2, 3]


def test_collect_events_handles_async_iterable():
    events = ADKSearchClient._collect_events(_async_events())
    assert events == [{"event": 0}, {"event": 1}, {"event": 2}]


def test_collect_events_safe_returns_partial_events_on_async_error():
    events, err = ADKSearchClient._collect_events_safe(_async_events_then_error())
    assert events == [{"event": 0}]
    assert isinstance(err, ValueError)


def test_collect_events_safe_returns_partial_events_on_sync_error():
    events, err = ADKSearchClient._collect_events_safe(_sync_events_then_error())
    assert events == [{"event": 0}]
    assert isinstance(err, ValueError)


def test_safe_json_dumps_handles_bytes_payloads():
    payload = {
        "chunk": b"hello",
        "nested": {"buf": bytearray(b"world"), "mv": memoryview(b"!")},
    }
    text = _safe_json_dumps(payload)
    assert '"hello"' in text
    assert '"world"' in text


def test_adk_search_is_available_reports_shared_gemini_setup_hint(monkeypatch):
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    client = ADKSearchClient()
    ok, reason = client.is_available()
    assert ok is False
    assert reason is not None
    assert "GOOGLE_API_KEY" in reason
    assert "scripts/sb-secrets set GOOGLE_API_KEY ..." in reason


def test_adk_search_accepts_legacy_gemini_api_key(monkeypatch):
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "legacy-key")
    client = ADKSearchClient()
    ok, reason = client.is_available()
    assert ok is True or reason == "google-adk is not installed."


def test_adk_search_defaults_to_resolved_state_dir(monkeypatch, tmp_path):
    resolved = (tmp_path / "state").resolve()
    monkeypatch.setattr(config, "get_state_dir", lambda: resolved)
    client = ADKSearchClient()
    assert client.state_dir == resolved


def test_adk_search_fallback_state_dir_is_not_repo_local(monkeypatch):
    def _raise() -> Path:
        raise RuntimeError("boom")

    monkeypatch.setattr(config, "get_state_dir", _raise)
    client = ADKSearchClient()
    assert client.state_dir == (Path.home() / ".secondbrain" / "state").resolve()
    repo_state = (Path(__file__).resolve().parents[2] / "brain" / "state").resolve()
    assert client.state_dir != repo_state
