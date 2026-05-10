"""Tests for push-to-talk (hold Space to record) functionality."""

from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from brain.voice.audio import (
    RecordResult,
    record_while_space_held,
    wait_for_space_press,
)

pytestmark = [pytest.mark.slow]

# Common patches needed because pytest redirects stdin (no fileno).
_TERM_PATCHES = {
    "termios.tcgetattr": [0] * 7,
    "termios.tcsetattr": None,
    "tty.setcbreak": None,
}


def _patch_terminal(**extra):
    """Return a stack of patches for terminal functions + stdin.fileno."""
    patches = {}
    # stdin.fileno returns a fake fd
    patches["sys.stdin"] = MagicMock(fileno=MagicMock(return_value=99))
    patches["os.isatty"] = True
    patches.update(extra)
    return patches


class _PatchCtx:
    """Context manager that applies multiple patches at once."""

    def __init__(self, **kwargs):
        self._patchers = []
        for target, val in kwargs.items():
            if val is None:
                self._patchers.append(patch(target))
            elif isinstance(val, MagicMock):
                self._patchers.append(patch(target, val))
            elif isinstance(val, bool):
                self._patchers.append(patch(target, return_value=val))
            elif isinstance(val, list):
                self._patchers.append(patch(target, return_value=val))
            elif callable(val):
                self._patchers.append(patch(target, side_effect=val))
            else:
                self._patchers.append(patch(target, val))

    def __enter__(self):
        mocks = []
        for p in self._patchers:
            mocks.append(p.__enter__())
        return mocks

    def __exit__(self, *exc):
        for p in reversed(self._patchers):
            p.__exit__(*exc)


class TestWaitForSpacePress:
    """Test wait_for_space_press key detection."""

    def test_returns_false_when_not_tty(self):
        with _PatchCtx(
            **{"sys.stdin": MagicMock(fileno=MagicMock(return_value=99))},
            **{"os.isatty": False},
            **{"termios.tcgetattr": [0] * 7},
            **{"termios.tcsetattr": None},
            **{"tty.setcbreak": None},
        ):
            result = wait_for_space_press()
            assert result is False

    def test_returns_true_on_space(self):
        with (
            _PatchCtx(
                **{"sys.stdin": MagicMock(fileno=MagicMock(return_value=99))},
                **{"os.isatty": True},
                **{"termios.tcgetattr": [0] * 7},
                **{"termios.tcsetattr": None},
                **{"tty.setcbreak": None},
            ),
            patch("select.select", return_value=([True], [], [])),
            patch("os.read", return_value=b" "),
        ):
            result = wait_for_space_press()
            assert result is True

    def test_returns_false_on_ctrl_c(self):
        with (
            _PatchCtx(
                **{"sys.stdin": MagicMock(fileno=MagicMock(return_value=99))},
                **{"os.isatty": True},
                **{"termios.tcgetattr": [0] * 7},
                **{"termios.tcsetattr": None},
                **{"tty.setcbreak": None},
            ),
            patch("select.select", return_value=([True], [], [])),
            patch("os.read", return_value=b"\x03"),
        ):
            result = wait_for_space_press()
            assert result is False

    def test_returns_false_on_ctrl_d(self):
        with (
            _PatchCtx(
                **{"sys.stdin": MagicMock(fileno=MagicMock(return_value=99))},
                **{"os.isatty": True},
                **{"termios.tcgetattr": [0] * 7},
                **{"termios.tcsetattr": None},
                **{"tty.setcbreak": None},
            ),
            patch("select.select", return_value=([True], [], [])),
            patch("os.read", return_value=b"\x04"),
        ):
            result = wait_for_space_press()
            assert result is False

    def test_ignores_non_space_keys(self):
        call_count = 0
        keys = [b"a", b"b", b" "]

        def _fake_read(fd, n):
            nonlocal call_count
            result = keys[call_count]
            call_count += 1
            return result

        with (
            _PatchCtx(
                **{"sys.stdin": MagicMock(fileno=MagicMock(return_value=99))},
                **{"os.isatty": True},
                **{"termios.tcgetattr": [0] * 7},
                **{"termios.tcsetattr": None},
                **{"tty.setcbreak": None},
            ),
            patch("select.select", return_value=([True], [], [])),
            patch("os.read", side_effect=_fake_read),
        ):
            result = wait_for_space_press()
            assert result is True
            assert call_count == 3

    def test_calls_prompt_cb(self):
        cb = MagicMock()
        with (
            _PatchCtx(
                **{"sys.stdin": MagicMock(fileno=MagicMock(return_value=99))},
                **{"os.isatty": True},
                **{"termios.tcgetattr": [0] * 7},
                **{"termios.tcsetattr": None},
                **{"tty.setcbreak": None},
            ),
            patch("select.select", return_value=([True], [], [])),
            patch("os.read", return_value=b" "),
        ):
            wait_for_space_press(prompt_cb=cb)
            cb.assert_called_once()


class TestRecordWhileSpaceHeld:
    """Test record_while_space_held."""

    def test_raises_when_no_sounddevice(self):
        with tempfile.TemporaryDirectory() as td:
            wav_path = Path(td) / "test.wav"
            with (
                _PatchCtx(
                    **{"sys.stdin": MagicMock(fileno=MagicMock(return_value=99))},
                    **{"os.isatty": True},
                    **{"termios.tcgetattr": [0] * 7},
                    **{"termios.tcsetattr": None},
                    **{"tty.setcbreak": None},
                ),
                patch("brain.voice.audio.sd", None),
            ):
                with pytest.raises(RuntimeError, match="sounddevice"):
                    record_while_space_held(wav_path)

    @pytest.mark.timeout(180)
    def test_records_and_stops_on_key_release(self):
        # Simulating a held-space-key recording loop legitimately takes
        # ~70s wall-clock; override the project-wide 60s pytest-timeout.
        with tempfile.TemporaryDirectory() as td:
            wav_path = Path(td) / "test.wav"
            on_start = MagicMock()
            on_stop = MagicMock()

            select_calls = 0

            def _fake_select(rlist, wlist, xlist, timeout):
                nonlocal select_calls
                select_calls += 1
                if select_calls == 1:
                    return ([True], [], [])
                return ([], [], [])

            fake_stream = MagicMock()
            fake_stream.__enter__ = MagicMock(return_value=fake_stream)
            fake_stream.__exit__ = MagicMock(return_value=False)

            with (
                _PatchCtx(
                    **{"sys.stdin": MagicMock(fileno=MagicMock(return_value=99))},
                    **{"os.isatty": True},
                    **{"termios.tcgetattr": [0] * 7},
                    **{"termios.tcsetattr": None},
                    **{"tty.setcbreak": None},
                ),
                patch("brain.voice.audio.sd") as mock_sd,
                patch("select.select", side_effect=_fake_select),
                patch("os.read", return_value=b" "),
            ):
                mock_sd.RawInputStream.return_value = fake_stream
                record_while_space_held(
                    wav_path,
                    on_start=on_start,
                    on_stop=on_stop,
                )

            on_start.assert_called_once()
            on_stop.assert_called_once()
            assert wav_path.exists()

    def test_stops_on_ctrl_c(self):
        with tempfile.TemporaryDirectory() as td:
            wav_path = Path(td) / "test.wav"

            fake_stream = MagicMock()
            fake_stream.__enter__ = MagicMock(return_value=fake_stream)
            fake_stream.__exit__ = MagicMock(return_value=False)

            with (
                _PatchCtx(
                    **{"sys.stdin": MagicMock(fileno=MagicMock(return_value=99))},
                    **{"os.isatty": True},
                    **{"termios.tcgetattr": [0] * 7},
                    **{"termios.tcsetattr": None},
                    **{"tty.setcbreak": None},
                ),
                patch("brain.voice.audio.sd") as mock_sd,
                patch("select.select", return_value=([True], [], [])),
                patch("os.read", return_value=b"\x03"),
            ):
                mock_sd.RawInputStream.return_value = fake_stream
                record_while_space_held(wav_path)

            assert wav_path.exists()

    def test_stops_on_non_space_key(self):
        with tempfile.TemporaryDirectory() as td:
            wav_path = Path(td) / "test.wav"

            fake_stream = MagicMock()
            fake_stream.__enter__ = MagicMock(return_value=fake_stream)
            fake_stream.__exit__ = MagicMock(return_value=False)

            with (
                _PatchCtx(
                    **{"sys.stdin": MagicMock(fileno=MagicMock(return_value=99))},
                    **{"os.isatty": True},
                    **{"termios.tcgetattr": [0] * 7},
                    **{"termios.tcsetattr": None},
                    **{"tty.setcbreak": None},
                ),
                patch("brain.voice.audio.sd") as mock_sd,
                patch("select.select", return_value=([True], [], [])),
                patch("os.read", return_value=b"q"),
            ):
                mock_sd.RawInputStream.return_value = fake_stream
                record_while_space_held(wav_path)

            assert wav_path.exists()


class TestVoiceIOPushToTalk:
    """Test VoiceIO push-to-talk integration."""

    def test_push_to_talk_falls_back_to_typing(self):
        """When Space press fails, falls back to typed input."""
        from brain.voice.io import VoiceIO
        from brain.voice.runtime import VoiceRuntimeConfig

        runtime = VoiceRuntimeConfig(
            enabled=True,
            mode="push-to-talk",
            wake_word=None,
            barge_in_enabled=True,
            vad_mode="energy",
            vad_silence_stop_ms=900,
            streaming_speak_enabled=False,
            stt_provider="whisper-cli",
            stt_model="base",
            stt_lang="en",
            tts_provider="system",
            tts_voice_id=None,
            tts_rate=175,
            save_to_config=False,
        )

        console = MagicMock()
        event_log = MagicMock()
        event_log.log_event = MagicMock()

        with patch.object(VoiceIO, "__init__", lambda self, **kw: None):
            io_obj = VoiceIO.__new__(VoiceIO)
            io_obj.console = console
            io_obj.event_log = event_log
            io_obj.runtime = runtime
            io_obj.session_id = None
            io_obj._tts = MagicMock()
            io_obj._stt = MagicMock()

            with patch("brain.voice.io.wait_for_space_press", return_value=False):
                console.input.return_value = "typed text"
                result = io_obj._push_to_talk_input()
                assert result == "typed text"

    def test_push_to_talk_records_on_space(self):
        """Records audio when Space is pressed."""
        from brain.voice.io import VoiceIO
        from brain.voice.runtime import VoiceRuntimeConfig

        runtime = VoiceRuntimeConfig(
            enabled=True,
            mode="push-to-talk",
            wake_word=None,
            barge_in_enabled=True,
            vad_mode="energy",
            vad_silence_stop_ms=900,
            streaming_speak_enabled=False,
            stt_provider="whisper-cli",
            stt_model="base",
            stt_lang="en",
            tts_provider="system",
            tts_voice_id=None,
            tts_rate=175,
            save_to_config=False,
        )

        console = MagicMock()
        event_log = MagicMock()
        event_log.log_event = MagicMock()

        with patch.object(VoiceIO, "__init__", lambda self, **kw: None):
            io_obj = VoiceIO.__new__(VoiceIO)
            io_obj.console = console
            io_obj.event_log = event_log
            io_obj.runtime = runtime
            io_obj.session_id = None
            io_obj._tts = MagicMock()
            io_obj._stt = MagicMock()
            io_obj._stt.transcribe.return_value = "hello world"

            mock_result = RecordResult(
                speech_started=True,
                speech_start_s=0.0,
                speech_end_s=2.0,
                frame_count=100,
            )

            with (
                patch("brain.voice.io.wait_for_space_press", return_value=True),
                patch("brain.voice.io.record_while_space_held", return_value=mock_result),
            ):
                result = io_obj._push_to_talk_input()
                assert result == "hello world"
                io_obj._stt.transcribe.assert_called_once()

    def test_push_to_talk_empty_on_no_audio(self):
        """Returns empty string when no audio captured."""
        from brain.voice.io import VoiceIO
        from brain.voice.runtime import VoiceRuntimeConfig

        runtime = VoiceRuntimeConfig(
            enabled=True,
            mode="push-to-talk",
            wake_word=None,
            barge_in_enabled=True,
            vad_mode="energy",
            vad_silence_stop_ms=900,
            streaming_speak_enabled=False,
            stt_provider="whisper-cli",
            stt_model="base",
            stt_lang="en",
            tts_provider="system",
            tts_voice_id=None,
            tts_rate=175,
            save_to_config=False,
        )

        console = MagicMock()
        event_log = MagicMock()
        event_log.log_event = MagicMock()

        with patch.object(VoiceIO, "__init__", lambda self, **kw: None):
            io_obj = VoiceIO.__new__(VoiceIO)
            io_obj.console = console
            io_obj.event_log = event_log
            io_obj.runtime = runtime
            io_obj.session_id = None
            io_obj._tts = MagicMock()
            io_obj._stt = MagicMock()

            mock_result = RecordResult(
                speech_started=False,
                speech_start_s=None,
                speech_end_s=None,
                frame_count=0,
            )

            with (
                patch("brain.voice.io.wait_for_space_press", return_value=True),
                patch("brain.voice.io.record_while_space_held", return_value=mock_result),
            ):
                result = io_obj._push_to_talk_input()
                assert result == ""
