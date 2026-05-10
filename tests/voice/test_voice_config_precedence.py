from __future__ import annotations

from brain.config import Settings
from brain.voice.runtime import resolve_voice_runtime_config


def test_voice_cli_overrides_config_for_stream_speak() -> None:
    settings = Settings()
    settings.voice.enabled = True
    settings.voice.streaming_speak.enabled = True

    runtime = resolve_voice_runtime_config(
        settings,
        voice_mode=None,
        vad_mode=None,
        vad_silence_stop_ms=None,
        stream_speak=False,
        barge_in=None,
        wake_word=None,
        voice_config_save=None,
    )

    assert runtime.enabled is True
    assert runtime.streaming_speak_enabled is False
