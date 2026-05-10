from __future__ import annotations
import pytest

import io

from rich.console import Console

from brain.voice.io import VoiceIO
from brain.voice.runtime import VoiceRuntimeConfig

pytestmark = [pytest.mark.slow]


class _EventLogStub:
    def __init__(self) -> None:
        self.events: list[str] = []

    def log_event(self, event_type: str, **kwargs) -> None:
        _ = kwargs
        self.events.append(event_type)


class _PlaybackStub:
    def __init__(self, **kwargs) -> None:
        _ = kwargs
        self.playing = True
        self.stop_calls = 0

    def stop(self) -> None:
        self.stop_calls += 1
        self.playing = False

    def is_playing(self) -> bool:
        return self.playing

    def close(self) -> None:
        return None


class _TTSStub:
    def __init__(self, **kwargs) -> None:
        _ = kwargs
        self.stop_calls = 0

    def speak_async(self, text: str) -> None:
        _ = text

    def stop(self) -> None:
        self.stop_calls += 1

    def close(self) -> None:
        return None


class _STTStub:
    def __init__(self, **kwargs) -> None:
        _ = kwargs

    def transcribe(self, wav_path) -> str:
        _ = wav_path
        return "hello"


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


def test_barge_in_stops_playback_when_speech_detected(monkeypatch) -> None:
    monkeypatch.setattr("brain.voice.io.PlaybackController", _PlaybackStub)
    monkeypatch.setattr("brain.voice.io.TextToSpeechQueue", _TTSStub)
    monkeypatch.setattr("brain.voice.io.SpeechToText", _STTStub)
    event_log = _EventLogStub()
    console = Console(file=io.StringIO(), force_terminal=False)
    voice_io = VoiceIO(console=console, event_log=event_log, runtime=_runtime())

    voice_io._on_speech_start(0.05)

    assert voice_io._playback.stop_calls == 1
    assert voice_io._tts.stop_calls == 1
    assert "voice.barge_in.triggered" in event_log.events
