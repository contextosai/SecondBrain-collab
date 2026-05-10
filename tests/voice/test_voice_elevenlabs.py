"""Tests for ElevenLabs voice adapter and integration."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from brain.voice.elevenlabs import (
    DEFAULT_OUTPUT_FORMAT,
    DEFAULT_STT_MODEL,  # scribe_v2
    DEFAULT_TTS_MODEL,
    DEFAULT_VOICE_ID,
    ElevenLabsAdapter,
)

pytestmark = [pytest.mark.slow]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@dataclass
class _FakeVoice:
    voice_id: str
    name: str
    labels: dict


def _make_adapter(**kwargs) -> ElevenLabsAdapter:
    """Create an adapter with a mocked client so no API key is needed."""
    adapter = ElevenLabsAdapter(**kwargs)
    adapter._client = MagicMock()
    return adapter


# ---------------------------------------------------------------------------
# Adapter lifecycle
# ---------------------------------------------------------------------------


class TestAdapterLifecycle:
    def test_lazy_client_not_created_on_init(self):
        adapter = ElevenLabsAdapter()
        assert adapter._client is None

    def test_missing_api_key_raises(self):
        adapter = ElevenLabsAdapter()
        with patch.dict(os.environ, {}, clear=True):
            os.environ.pop("ELEVENLABS_API_KEY", None)
            with pytest.raises(RuntimeError, match="ELEVENLABS_API_KEY"):
                _ = adapter.client

    def test_api_key_from_env(self):
        adapter = ElevenLabsAdapter()
        mock_cls = MagicMock()
        with (
            patch.dict(os.environ, {"ELEVENLABS_API_KEY": "test_key"}),
            patch.dict("sys.modules", {"elevenlabs": MagicMock(ElevenLabs=mock_cls)}),
        ):
            adapter._client = None
            _ = adapter.client
            mock_cls.assert_called_once_with(api_key="test_key")

    def test_defaults(self):
        adapter = ElevenLabsAdapter()
        assert adapter.voice_id == DEFAULT_VOICE_ID
        assert adapter.tts_model == DEFAULT_TTS_MODEL
        assert adapter.output_format == DEFAULT_OUTPUT_FORMAT

    def test_custom_params(self):
        adapter = ElevenLabsAdapter(
            voice_id="custom_id",
            tts_model="eleven_turbo_v2_5",
            output_format="mp3_44100_128",
        )
        assert adapter.voice_id == "custom_id"
        assert adapter.tts_model == "eleven_turbo_v2_5"
        assert adapter.output_format == "mp3_44100_128"

    def test_none_voice_id_uses_default(self):
        adapter = ElevenLabsAdapter(voice_id=None)
        assert adapter.voice_id == DEFAULT_VOICE_ID


# ---------------------------------------------------------------------------
# TTS — file synthesis
# ---------------------------------------------------------------------------


class TestTTSSynthesis:
    def test_synthesize_to_file_writes_chunks(self, tmp_path):
        adapter = _make_adapter()
        chunks = [b"chunk1", b"chunk2", b"chunk3"]
        adapter._client.text_to_speech.convert.return_value = iter(chunks)

        result = adapter.synthesize_to_file("Hello world")

        assert result.exists()
        assert result.read_bytes() == b"chunk1chunk2chunk3"
        assert result.suffix == ".mp3"
        result.unlink()

    def test_synthesize_to_file_wav_suffix(self, tmp_path):
        adapter = _make_adapter(output_format="pcm_22050")
        adapter._client.text_to_speech.convert.return_value = iter([b"data"])

        result = adapter.synthesize_to_file("test")

        assert result.suffix == ".wav"
        result.unlink()

    def test_synthesize_passes_correct_params(self):
        adapter = _make_adapter(
            voice_id="v1",
            tts_model="model1",
            output_format="mp3_44100_128",
        )
        adapter._client.text_to_speech.convert.return_value = iter([b"x"])

        result = adapter.synthesize_to_file("hello")

        adapter._client.text_to_speech.convert.assert_called_once_with(
            text="hello",
            voice_id="v1",
            model_id="model1",
            output_format="mp3_44100_128",
        )
        result.unlink()

    def test_synthesize_empty_chunks(self):
        adapter = _make_adapter()
        adapter._client.text_to_speech.convert.return_value = iter([])

        result = adapter.synthesize_to_file("hello")

        assert result.exists()
        assert result.read_bytes() == b""
        result.unlink()


# ---------------------------------------------------------------------------
# TTS — streaming
# ---------------------------------------------------------------------------


class TestTTSStreaming:
    def test_streaming_returns_iterator(self):
        adapter = _make_adapter()
        chunks = [b"a", b"b", b"c"]
        adapter._client.text_to_speech.convert_as_stream.return_value = iter(chunks)

        result = list(adapter.synthesize_streaming("test"))

        assert result == chunks

    def test_streaming_passes_correct_params(self):
        adapter = _make_adapter(voice_id="v2", tts_model="m2", output_format="mp3_22050_32")
        adapter._client.text_to_speech.convert_as_stream.return_value = iter([])

        list(adapter.synthesize_streaming("hello"))

        adapter._client.text_to_speech.convert_as_stream.assert_called_once_with(
            text="hello",
            voice_id="v2",
            model_id="m2",
            output_format="mp3_22050_32",
        )


# ---------------------------------------------------------------------------
# STT
# ---------------------------------------------------------------------------


class TestSTT:
    def test_transcribe(self, tmp_path):
        adapter = _make_adapter()
        audio_file = tmp_path / "test.wav"
        audio_file.write_bytes(b"fake audio data")

        adapter._client.speech_to_text.convert.return_value = SimpleNamespace(text="Hello world")

        result = adapter.transcribe(audio_file, lang="en")

        assert result == "Hello world"
        adapter._client.speech_to_text.convert.assert_called_once()
        call_kwargs = adapter._client.speech_to_text.convert.call_args
        assert call_kwargs.kwargs["model_id"] == DEFAULT_STT_MODEL
        assert call_kwargs.kwargs["language_code"] == "en"

    def test_transcribe_empty_result(self, tmp_path):
        adapter = _make_adapter()
        audio_file = tmp_path / "test.wav"
        audio_file.write_bytes(b"data")

        adapter._client.speech_to_text.convert.return_value = SimpleNamespace(text="")

        result = adapter.transcribe(audio_file)

        assert result == ""

    def test_transcribe_none_text(self, tmp_path):
        adapter = _make_adapter()
        audio_file = tmp_path / "test.wav"
        audio_file.write_bytes(b"data")

        adapter._client.speech_to_text.convert.return_value = SimpleNamespace(text=None)

        result = adapter.transcribe(audio_file)

        assert result == ""

    def test_transcribe_strips_whitespace(self, tmp_path):
        adapter = _make_adapter()
        audio_file = tmp_path / "test.wav"
        audio_file.write_bytes(b"data")

        adapter._client.speech_to_text.convert.return_value = SimpleNamespace(text="  spaced out  ")

        result = adapter.transcribe(audio_file)

        assert result == "spaced out"


# ---------------------------------------------------------------------------
# Voice listing
# ---------------------------------------------------------------------------


class TestVoiceListing:
    def test_list_voices(self):
        adapter = _make_adapter()
        adapter._client.voices.get_all.return_value = SimpleNamespace(
            voices=[
                _FakeVoice("id1", "Alice", {"accent": "british"}),
                _FakeVoice("id2", "Bob", {}),
            ]
        )

        result = adapter.list_voices()

        assert len(result) == 2
        assert result[0] == {"voice_id": "id1", "name": "Alice", "labels": {"accent": "british"}}
        assert result[1] == {"voice_id": "id2", "name": "Bob", "labels": {}}

    def test_list_voices_empty(self):
        adapter = _make_adapter()
        adapter._client.voices.get_all.return_value = SimpleNamespace(voices=[])

        result = adapter.list_voices()

        assert result == []

    def test_list_voices_none_labels(self):
        adapter = _make_adapter()
        adapter._client.voices.get_all.return_value = SimpleNamespace(
            voices=[_FakeVoice("id1", "Test", None)]
        )

        result = adapter.list_voices()

        assert result[0]["labels"] == {}


# ---------------------------------------------------------------------------
# TTS queue integration
# ---------------------------------------------------------------------------


class TestTTSQueueIntegration:
    def test_tts_queue_dispatches_to_elevenlabs(self):
        from brain.voice.playback import PlaybackController
        from brain.voice.tts import TextToSpeechQueue

        adapter = _make_adapter()
        adapter._client.text_to_speech.convert.return_value = iter([b"audio"])

        playback = MagicMock(spec=PlaybackController)
        tts = TextToSpeechQueue(
            provider="elevenlabs",
            voice_id="test",
            rate=175,
            playback=playback,
            elevenlabs_adapter=adapter,
        )

        result = tts._synthesize_to_file("hello")

        assert result is not None
        assert result.exists()
        result.unlink()
        tts.close()

    def test_tts_queue_creates_adapter_if_none(self):
        from brain.voice.playback import PlaybackController
        from brain.voice.tts import TextToSpeechQueue

        playback = MagicMock(spec=PlaybackController)
        tts = TextToSpeechQueue(
            provider="elevenlabs",
            voice_id="test",
            rate=175,
            playback=playback,
            elevenlabs_adapter=None,
        )

        mock_adapter = MagicMock()
        mock_adapter.synthesize_to_file.return_value = Path("/tmp/fake.mp3")

        with patch(
            "brain.voice.elevenlabs.ElevenLabsAdapter",
            return_value=mock_adapter,
        ):
            result = tts._synthesize_to_file("hello")

        assert result == Path("/tmp/fake.mp3")
        tts.close()

    def test_tts_queue_reuses_shared_adapter(self):
        from brain.voice.playback import PlaybackController
        from brain.voice.tts import TextToSpeechQueue

        adapter = _make_adapter()
        adapter._client.text_to_speech.convert.side_effect = [
            iter([b"audio1"]),
            iter([b"audio2"]),
        ]

        playback = MagicMock(spec=PlaybackController)
        tts = TextToSpeechQueue(
            provider="elevenlabs",
            voice_id="test",
            rate=175,
            playback=playback,
            elevenlabs_adapter=adapter,
        )

        r1 = tts._synthesize_to_file("first")
        r2 = tts._synthesize_to_file("second")

        # Same adapter instance used both times
        assert adapter._client.text_to_speech.convert.call_count == 2
        r1.unlink()
        r2.unlink()
        tts.close()


# ---------------------------------------------------------------------------
# STT provider dispatch
# ---------------------------------------------------------------------------


class TestSTTProviderDispatch:
    def test_stt_dispatches_to_elevenlabs(self, tmp_path):
        from brain.voice.stt import SpeechToText

        wav = tmp_path / "test.wav"
        wav.write_bytes(b"fake")

        mock_adapter = MagicMock()
        mock_adapter.transcribe.return_value = "hello"

        with patch("brain.voice.elevenlabs.ElevenLabsAdapter", return_value=mock_adapter):
            stt = SpeechToText(provider="elevenlabs", model="scribe_v1", lang="en")
            result = stt.transcribe(wav)

        assert result == "hello"
        mock_adapter.transcribe.assert_called_once_with(wav, lang="en")


# ---------------------------------------------------------------------------
# VoiceIO session-scoped adapter
# ---------------------------------------------------------------------------


class TestVoiceIOAdapterSession:
    def _make_runtime(self, tts_provider="elevenlabs", stt_provider="whisper-cli"):
        from brain.voice.runtime import VoiceRuntimeConfig

        return VoiceRuntimeConfig(
            enabled=True,
            mode="push-to-talk",
            wake_word=None,
            barge_in_enabled=True,
            vad_mode="energy",
            vad_silence_stop_ms=900,
            streaming_speak_enabled=False,
            stt_provider=stt_provider,
            stt_model="base",
            stt_lang="en",
            tts_provider=tts_provider,
            tts_voice_id="test_voice",
            tts_rate=175,
            elevenlabs_tts_model="eleven_multilingual_v2",
            elevenlabs_output_format="mp3_22050_32",
            save_to_config=False,
        )

    def test_adapter_created_for_elevenlabs_tts(self):
        from brain.voice.io import VoiceIO

        runtime = self._make_runtime(tts_provider="elevenlabs")
        mock_adapter_cls = MagicMock()

        with patch("brain.voice.elevenlabs.ElevenLabsAdapter", mock_adapter_cls):
            io = VoiceIO(
                console=MagicMock(),
                event_log=MagicMock(),
                runtime=runtime,
            )
            mock_adapter_cls.assert_called_once_with(
                voice_id="test_voice",
                tts_model="eleven_multilingual_v2",
                output_format="mp3_22050_32",
            )
            io.close()

    def test_adapter_created_for_elevenlabs_stt(self):
        from brain.voice.io import VoiceIO

        runtime = self._make_runtime(tts_provider="system", stt_provider="elevenlabs")
        mock_adapter_cls = MagicMock()

        with patch("brain.voice.elevenlabs.ElevenLabsAdapter", mock_adapter_cls):
            io = VoiceIO(
                console=MagicMock(),
                event_log=MagicMock(),
                runtime=runtime,
            )
            mock_adapter_cls.assert_called_once()
            io.close()

    def test_no_adapter_for_local_providers(self):
        from brain.voice.io import VoiceIO

        runtime = self._make_runtime(tts_provider="system", stt_provider="whisper-cli")

        io = VoiceIO(
            console=MagicMock(),
            event_log=MagicMock(),
            runtime=runtime,
        )
        assert io._tts._elevenlabs is None
        io.close()

    def test_adapter_shared_with_tts_queue(self):
        from brain.voice.io import VoiceIO

        runtime = self._make_runtime(tts_provider="elevenlabs")
        mock_adapter = MagicMock()
        mock_adapter_cls = MagicMock(return_value=mock_adapter)

        with patch("brain.voice.elevenlabs.ElevenLabsAdapter", mock_adapter_cls):
            io = VoiceIO(
                console=MagicMock(),
                event_log=MagicMock(),
                runtime=runtime,
            )
            assert io._tts._elevenlabs is mock_adapter
            io.close()


# ---------------------------------------------------------------------------
# Auto-detection: ELEVENLABS_API_KEY upgrades defaults
# ---------------------------------------------------------------------------


class TestAutoDetection:
    # Clear all SB_VOICE_* env vars so the real .env doesn't leak into tests
    _VOICE_ENV_KEYS = [
        "SB_VOICE_ENABLED",
        "SB_VOICE_MODE",
        "SB_VOICE_WAKE_WORD",
        "SB_VOICE_STT_PROVIDER",
        "SB_VOICE_STT_MODEL",
        "SB_VOICE_STT_LANG",
        "SB_VOICE_TTS_PROVIDER",
        "SB_VOICE_TTS_VOICE_ID",
        "SB_VOICE_TTS_RATE",
        "SB_VOICE_ELEVENLABS_MODEL",
        "SB_VOICE_ELEVENLABS_OUTPUT_FORMAT",
        "SB_VOICE_VAD_MODE",
        "SB_VOICE_VAD_SILENCE_STOP_MS",
        "SB_VOICE_STREAM_SPEAK",
        "SB_VOICE_BARGE_IN",
    ]

    def _resolve(
        self,
        *,
        env_key=True,
        tts_provider=None,
        stt_provider=None,
        stream_speak=None,
        extra_env=None,
    ):
        from brain.config import Settings
        from brain.voice.runtime import resolve_voice_runtime_config

        settings = Settings()
        env = {"ELEVENLABS_API_KEY": "sk_test"} if env_key else {}
        if extra_env:
            env.update(extra_env)
        with patch.dict(os.environ, env, clear=False):
            # Remove real SB_VOICE_* so tests are isolated
            for k in self._VOICE_ENV_KEYS:
                if k not in (extra_env or {}):
                    os.environ.pop(k, None)
            if not env_key:
                os.environ.pop("ELEVENLABS_API_KEY", None)
            return resolve_voice_runtime_config(
                settings,
                voice_mode=None,
                vad_mode=None,
                vad_silence_stop_ms=None,
                stream_speak=stream_speak,
                barge_in=None,
                wake_word=None,
                voice_config_save=False,
                tts_provider=tts_provider,
                stt_provider=stt_provider,
            )

    def test_auto_upgrades_tts_when_key_present(self):
        rc = self._resolve(env_key=True)
        assert rc.tts_provider == "elevenlabs"

    def test_auto_upgrades_stt_when_key_present(self):
        rc = self._resolve(env_key=True)
        assert rc.stt_provider == "elevenlabs"

    def test_auto_enables_streaming_speak(self):
        rc = self._resolve(env_key=True)
        assert rc.streaming_speak_enabled is True

    def test_no_upgrade_without_key(self):
        rc = self._resolve(env_key=False)
        assert rc.tts_provider == "system"
        assert rc.stt_provider == "whisper-cli"

    def test_explicit_provider_not_overridden(self):
        rc = self._resolve(env_key=True, tts_provider="pyttsx3", stt_provider="openai")
        assert rc.tts_provider == "pyttsx3"
        assert rc.stt_provider == "openai"

    def test_explicit_stream_speak_false_respected(self):
        rc = self._resolve(env_key=True, stream_speak=False)
        assert rc.streaming_speak_enabled is False

    # --- Env var resolution tests ---

    def test_env_tts_provider_overrides_config(self):
        rc = self._resolve(env_key=False, extra_env={"SB_VOICE_TTS_PROVIDER": "pyttsx3"})
        assert rc.tts_provider == "pyttsx3"

    def test_env_stt_provider_overrides_config(self):
        rc = self._resolve(env_key=False, extra_env={"SB_VOICE_STT_PROVIDER": "openai"})
        assert rc.stt_provider == "openai"

    def test_env_stt_lang(self):
        rc = self._resolve(env_key=True, extra_env={"SB_VOICE_STT_LANG": "hi"})
        assert rc.stt_lang == "hi"

    def test_env_voice_id(self):
        rc = self._resolve(env_key=True, extra_env={"SB_VOICE_TTS_VOICE_ID": "custom123"})
        assert rc.tts_voice_id == "custom123"

    def test_env_elevenlabs_model(self):
        rc = self._resolve(
            env_key=True,
            extra_env={"SB_VOICE_ELEVENLABS_MODEL": "eleven_turbo_v2_5"},
        )
        assert rc.elevenlabs_tts_model == "eleven_turbo_v2_5"

    def test_env_elevenlabs_output_format(self):
        rc = self._resolve(
            env_key=True,
            extra_env={"SB_VOICE_ELEVENLABS_OUTPUT_FORMAT": "mp3_44100_128"},
        )
        assert rc.elevenlabs_output_format == "mp3_44100_128"

    def test_env_vad_mode(self):
        rc = self._resolve(env_key=True, extra_env={"SB_VOICE_VAD_MODE": "webrtcvad"})
        assert rc.vad_mode == "webrtcvad"

    def test_env_vad_silence_stop_ms(self):
        rc = self._resolve(env_key=True, extra_env={"SB_VOICE_VAD_SILENCE_STOP_MS": "500"})
        assert rc.vad_silence_stop_ms == 500

    def test_env_stream_speak(self):
        rc = self._resolve(env_key=False, extra_env={"SB_VOICE_STREAM_SPEAK": "false"})
        assert rc.streaming_speak_enabled is False

    def test_env_barge_in(self):
        rc = self._resolve(env_key=True, extra_env={"SB_VOICE_BARGE_IN": "false"})
        assert rc.barge_in_enabled is False

    def test_env_mode(self):
        rc = self._resolve(env_key=True, extra_env={"SB_VOICE_MODE": "hot-mic"})
        assert rc.mode == "hot-mic"

    def test_env_enabled(self):
        rc = self._resolve(env_key=False, extra_env={"SB_VOICE_ENABLED": "true"})
        assert rc.enabled is True

    def test_cli_beats_env(self):
        """CLI flags take precedence over env vars."""
        rc = self._resolve(
            env_key=True,
            tts_provider="system",
            stt_provider="whisper-cli",
            extra_env={
                "SB_VOICE_TTS_PROVIDER": "elevenlabs",
                "SB_VOICE_STT_PROVIDER": "elevenlabs",
            },
        )
        assert rc.tts_provider == "system"
        assert rc.stt_provider == "whisper-cli"
