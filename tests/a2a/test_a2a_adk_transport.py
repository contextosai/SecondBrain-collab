"""Tests for optional ADK A2A transport helpers."""

from __future__ import annotations

from brain.a2a.adk_transport import ADKA2ATransport


def test_adk_a2a_transport_requires_google_api_key(monkeypatch) -> None:
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    transport = ADKA2ATransport()
    ok, reason = transport.is_available()
    assert ok is False
    assert reason is not None
    assert "GOOGLE_API_KEY" in reason
    assert "scripts/sb-secrets set GOOGLE_API_KEY ..." in reason


def test_adk_a2a_transport_accepts_legacy_gemini_api_key(monkeypatch) -> None:
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "legacy-key")
    transport = ADKA2ATransport()
    ok, reason = transport.is_available()
    assert ok is False
    assert reason is not None
    assert "dependencies unavailable" in reason.lower()
    assert "a2a" in reason.lower()


def test_adk_a2a_agent_card_url_keeps_explicit_json_path() -> None:
    url = ADKA2ATransport._agent_card_url("https://example.com/a2a/agent-card.json")
    assert url == "https://example.com/a2a/agent-card.json"


def test_adk_a2a_agent_card_url_appends_well_known_suffix() -> None:
    url = ADKA2ATransport._agent_card_url("https://example.com/a2a/research")
    assert url.endswith("agent-card.json")
