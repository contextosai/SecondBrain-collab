from __future__ import annotations

import io

import pytest
from rich.console import Console

from brain.voice.io import VoiceIO
from brain.voice.runtime import VoiceRuntimeConfig

pytestmark = [pytest.mark.slow]


class _EventLogStub:
    def log_event(self, event_type: str, **kwargs) -> None:
        _ = (event_type, kwargs)


class _PlaybackStub:
    def __init__(self, **kwargs) -> None:
        _ = kwargs

    def stop(self) -> None:
        return None

    def is_playing(self) -> bool:
        return False

    def close(self) -> None:
        return None


class _TTSStub:
    def __init__(self, **kwargs) -> None:
        _ = kwargs
        self.spoken: list[str] = []

    def speak_async(self, text: str) -> None:
        self.spoken.append(text)

    def stop(self) -> None:
        return None

    def close(self) -> None:
        return None


class _STTStub:
    def __init__(self, **kwargs) -> None:
        _ = kwargs

    def transcribe(self, wav_path) -> str:
        _ = wav_path
        return ""


def _runtime() -> VoiceRuntimeConfig:
    return VoiceRuntimeConfig(
        enabled=True,
        mode="vad",
        wake_word=None,
        barge_in_enabled=True,
        vad_mode="energy",
        vad_silence_stop_ms=900,
        streaming_speak_enabled=True,
        stt_provider="whisper-cli",
        stt_model="base",
        stt_lang="en",
        tts_provider="system",
        tts_voice_id=None,
        tts_rate=175,
        save_to_config=False,
    )


def test_voice_io_streaming_speak_flushes_without_duplication(monkeypatch) -> None:
    monkeypatch.setattr("brain.voice.io.PlaybackController", _PlaybackStub)
    monkeypatch.setattr("brain.voice.io.TextToSpeechQueue", _TTSStub)
    monkeypatch.setattr("brain.voice.io.SpeechToText", _STTStub)
    voice_io = VoiceIO(
        console=Console(file=io.StringIO(), force_terminal=False),
        event_log=_EventLogStub(),
        runtime=_runtime(),
    )

    voice_io.render_assistant_delta("Hello world. This is ")
    voice_io.render_assistant_delta("a test response")
    voice_io.render_assistant_final("Hello world. This is a test response", streamed=True)

    assert voice_io._tts.spoken == ["Hello world.", "This is a test response"]


def test_voice_io_non_stream_final_speaks_once(monkeypatch) -> None:
    monkeypatch.setattr("brain.voice.io.PlaybackController", _PlaybackStub)
    monkeypatch.setattr("brain.voice.io.TextToSpeechQueue", _TTSStub)
    monkeypatch.setattr("brain.voice.io.SpeechToText", _STTStub)
    voice_io = VoiceIO(
        console=Console(file=io.StringIO(), force_terminal=False),
        event_log=_EventLogStub(),
        runtime=_runtime(),
    )

    voice_io.render_assistant_final("Single final sentence.", streamed=False)

    assert voice_io._tts.spoken == ["Single final sentence."]
