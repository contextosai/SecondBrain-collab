from __future__ import annotations

from datetime import UTC, datetime

from brain.config import Settings, reset_settings
from brain.providers import make_provider, register_provider
from brain.providers.base import LLMProvider, ProviderResult
from brain.time_policy import (
    TEMPORAL_PROMPT_MARKER,
    effective_timezone_name,
    format_human_datetime,
    inject_temporal_policy,
    parse_user_datetime,
)


def test_time_policy_explicit_timezone_override_formats_local_time() -> None:
    settings = Settings()
    settings.time.timezone = "Asia/Kolkata"

    rendered = format_human_datetime(datetime(2026, 3, 8, 10, 0, tzinfo=UTC), settings)

    assert effective_timezone_name(settings) == "Asia/Kolkata"
    assert rendered == "2026-03-08 03:30 PM IST"


def test_time_policy_parses_naive_user_datetime_as_local() -> None:
    settings = Settings()
    settings.time.timezone = "Asia/Kolkata"

    parsed = parse_user_datetime("2026-03-08T10:00:00", settings)

    assert parsed is not None
    assert parsed.isoformat() == "2026-03-08T10:00:00+05:30"


def test_time_policy_injection_dedupes_existing_temporal_block() -> None:
    settings = Settings()
    messages = [{"role": "system", "content": f"{TEMPORAL_PROMPT_MARKER}\nAlready present."}]

    injected = inject_temporal_policy(messages, settings)

    assert injected == messages


def test_make_provider_wraps_messages_with_temporal_policy(tmp_path, monkeypatch) -> None:
    config_path = tmp_path / "missing-config.yaml"
    monkeypatch.setenv("SB_CONFIG", str(config_path))
    reset_settings()

    captured: dict[str, object] = {}

    class _CaptureProvider(LLMProvider):
        def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
            captured["messages"] = messages
            return ProviderResult(text="ok")

    register_provider("capture_time", lambda model: _CaptureProvider())
    provider = make_provider("capture_time", None)

    result = provider.generate(
        messages=[{"role": "user", "content": "What should I do today?"}], tools=[]
    )

    assert result.text == "ok"
    injected_messages = captured["messages"]
    assert isinstance(injected_messages, list)
    assert injected_messages[0]["role"] == "system"
    assert TEMPORAL_PROMPT_MARKER in injected_messages[0]["content"]

    monkeypatch.delenv("SB_CONFIG", raising=False)
    reset_settings()
