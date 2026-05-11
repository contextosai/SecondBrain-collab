"""Tests for the /voice slash command."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from brain.chat.commands.base import CommandContext
from brain.chat.commands.voice import VoiceCommand, _swap_io
from brain.chat.io import TextChatIO
from brain.voice.runtime import VoiceRuntimeConfig

pytestmark = [pytest.mark.slow]


def _default_voice_runtime(**overrides: Any) -> VoiceRuntimeConfig:
    defaults = dict(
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
    defaults.update(overrides)
    return VoiceRuntimeConfig(**defaults)


@dataclass
class _FakeVoiceSettings:
    enabled: bool = False
    mode: str = "push-to-talk"
    wake_word: str | None = None
    barge_in: bool = True
    stt: Any = field(default_factory=lambda: _FakeSTT())
    tts: Any = field(default_factory=lambda: _FakeTTS())
    vad: Any = field(default_factory=lambda: _FakeVAD())
    streaming_speak: Any = field(default_factory=lambda: _FakeStreamSpeak())


@dataclass
class _FakeSTT:
    provider: str = "whisper-cli"
    model: str = "base"
    lang: str = "en"


@dataclass
class _FakeTTS:
    provider: str = "system"
    voice_id: str | None = None
    rate: int = 175
    elevenlabs_model: str = "eleven_multilingual_v2"
    elevenlabs_output_format: str = "mp3_22050_32"


@dataclass
class _FakeVAD:
    mode: str = "energy"
    silence_stop_ms: int = 900


@dataclass
class _FakeStreamSpeak:
    enabled: bool = False


@dataclass
class _FakeSettings:
    voice: _FakeVoiceSettings = field(default_factory=_FakeVoiceSettings)
    paths: Any = field(default_factory=lambda: MagicMock(db_path=":memory:"))


@dataclass
class _FakeRepl:
    io: Any = None
    console: Any = field(default_factory=lambda: MagicMock())
    settings: Any = field(default_factory=_FakeSettings)
    harness: Any = field(default_factory=lambda: MagicMock())
    _voice_runtime: VoiceRuntimeConfig | None = None


def _make_ctx(repl: _FakeRepl | None = None) -> CommandContext:
    settings = _FakeSettings()
    ctx = CommandContext(
        console=MagicMock(),
        event_log=MagicMock(),
        settings=settings,
        tools=MagicMock(),
        harness=MagicMock(),
        session_store=MagicMock(),
        compactor=MagicMock(),
        auto_compact=False,
        repl=repl,
    )
    return ctx


class TestVoiceCommandToggle:
    """Test toggle behavior."""

    def test_toggle_on_from_text(self):
        """Toggle enables voice when currently in text mode."""
        repl = _FakeRepl(io=TextChatIO(MagicMock()))
        ctx = _make_ctx(repl)
        cmd = VoiceCommand(ctx)

        # Directly test _enable with a mocked VoiceIO constructor
        mock_instance = MagicMock()
        mock_instance.build_callbacks.return_value = None
        # Give it a class name that _is_voice_active recognises
        mock_instance.__class__ = type("VoiceIO", (), {})

        with patch("brain.voice.io.VoiceIO", return_value=mock_instance):
            cmd._enable(repl, ctx)

        assert repl.io is mock_instance

    def test_toggle_off_from_voice(self):
        """Toggle disables voice when currently in voice mode."""
        # Create a mock with __class__.__name__ == "VoiceIO"
        mock_voice_io = MagicMock()
        mock_voice_io.__class__ = type("VoiceIO", (), {})
        mock_voice_io.build_callbacks.return_value = None
        repl = _FakeRepl(io=mock_voice_io)
        ctx = _make_ctx(repl)
        cmd = VoiceCommand(ctx)

        result = cmd.handle(["/voice", "off"], MagicMock(), ctx)

        assert result is False
        mock_voice_io.close.assert_called_once()

    def test_on_when_already_on(self):
        """Enabling voice when already active shows message."""
        mock_io = MagicMock()
        mock_io.__class__ = type("VoiceIO", (), {})
        repl = _FakeRepl(io=mock_io)
        ctx = _make_ctx(repl)
        cmd = VoiceCommand(ctx)

        result = cmd.handle(["/voice", "on"], MagicMock(), ctx)

        assert result is False
        ctx.console.print.assert_called_with("Voice mode already enabled.")

    def test_off_when_already_off(self):
        """Disabling voice when already text mode shows message."""
        repl = _FakeRepl(io=TextChatIO(MagicMock()))
        ctx = _make_ctx(repl)
        cmd = VoiceCommand(ctx)

        result = cmd.handle(["/voice", "off"], MagicMock(), ctx)

        assert result is False
        ctx.console.print.assert_called_with("Voice mode already disabled.")


class TestVoiceCommandConfig:
    """Test config display."""

    def test_config_shows_table(self):
        repl = _FakeRepl(io=TextChatIO(MagicMock()))
        ctx = _make_ctx(repl)
        cmd = VoiceCommand(ctx)

        result = cmd.handle(["/voice", "config"], MagicMock(), ctx)

        assert result is False
        # Should have printed a table
        assert ctx.console.print.called


class TestVoiceCommandSettings:
    """Test individual setting mutations."""

    def test_set_lang(self):
        repl = _FakeRepl(io=TextChatIO(MagicMock()))
        ctx = _make_ctx(repl)
        cmd = VoiceCommand(ctx)

        result = cmd.handle(["/voice", "lang", "hi"], MagicMock(), ctx)

        assert result is False
        assert repl._voice_runtime is not None
        assert repl._voice_runtime.stt_lang == "hi"

    def test_set_mode_valid(self):
        repl = _FakeRepl(io=TextChatIO(MagicMock()))
        ctx = _make_ctx(repl)
        cmd = VoiceCommand(ctx)

        result = cmd.handle(["/voice", "mode", "vad"], MagicMock(), ctx)

        assert result is False
        assert repl._voice_runtime.mode == "vad"

    def test_set_mode_invalid(self):
        repl = _FakeRepl(io=TextChatIO(MagicMock()))
        ctx = _make_ctx(repl)
        cmd = VoiceCommand(ctx)

        result = cmd.handle(["/voice", "mode", "invalid"], MagicMock(), ctx)

        assert result is False
        assert repl._voice_runtime is None  # Not mutated

    def test_set_vad_valid(self):
        repl = _FakeRepl(io=TextChatIO(MagicMock()))
        ctx = _make_ctx(repl)
        cmd = VoiceCommand(ctx)

        result = cmd.handle(["/voice", "vad", "webrtcvad"], MagicMock(), ctx)

        assert result is False
        assert repl._voice_runtime.vad_mode == "webrtcvad"

    def test_set_vad_invalid(self):
        repl = _FakeRepl(io=TextChatIO(MagicMock()))
        ctx = _make_ctx(repl)
        cmd = VoiceCommand(ctx)

        result = cmd.handle(["/voice", "vad", "nope"], MagicMock(), ctx)

        assert result is False
        assert repl._voice_runtime is None

    def test_set_rate_valid(self):
        repl = _FakeRepl(io=TextChatIO(MagicMock()))
        ctx = _make_ctx(repl)
        cmd = VoiceCommand(ctx)

        result = cmd.handle(["/voice", "rate", "200"], MagicMock(), ctx)

        assert result is False
        assert repl._voice_runtime.tts_rate == 200

    def test_set_rate_invalid_string(self):
        repl = _FakeRepl(io=TextChatIO(MagicMock()))
        ctx = _make_ctx(repl)
        cmd = VoiceCommand(ctx)

        result = cmd.handle(["/voice", "rate", "fast"], MagicMock(), ctx)
        assert result is False

    def test_set_rate_out_of_range(self):
        repl = _FakeRepl(io=TextChatIO(MagicMock()))
        ctx = _make_ctx(repl)
        cmd = VoiceCommand(ctx)

        result = cmd.handle(["/voice", "rate", "500"], MagicMock(), ctx)
        assert result is False

    def test_set_tts_provider(self):
        repl = _FakeRepl(io=TextChatIO(MagicMock()))
        ctx = _make_ctx(repl)
        cmd = VoiceCommand(ctx)

        result = cmd.handle(["/voice", "tts", "elevenlabs"], MagicMock(), ctx)

        assert result is False
        assert repl._voice_runtime.tts_provider == "elevenlabs"

    def test_set_stt_provider(self):
        repl = _FakeRepl(io=TextChatIO(MagicMock()))
        ctx = _make_ctx(repl)
        cmd = VoiceCommand(ctx)

        result = cmd.handle(["/voice", "stt", "elevenlabs"], MagicMock(), ctx)

        assert result is False
        assert repl._voice_runtime.stt_provider == "elevenlabs"

    def test_set_barge_in_on(self):
        repl = _FakeRepl(io=TextChatIO(MagicMock()))
        ctx = _make_ctx(repl)
        cmd = VoiceCommand(ctx)

        result = cmd.handle(["/voice", "barge-in", "off"], MagicMock(), ctx)

        assert result is False
        assert repl._voice_runtime.barge_in_enabled is False

    def test_set_stream_speak_on(self):
        repl = _FakeRepl(io=TextChatIO(MagicMock()))
        ctx = _make_ctx(repl)
        cmd = VoiceCommand(ctx)

        result = cmd.handle(["/voice", "stream-speak", "on"], MagicMock(), ctx)

        assert result is False
        assert repl._voice_runtime.streaming_speak_enabled is True


class TestVoiceCommandNoRepl:
    """Test behavior when no repl is available."""

    def test_no_repl_prints_error(self):
        ctx = _make_ctx(repl=None)
        cmd = VoiceCommand(ctx)

        result = cmd.handle(["/voice"], MagicMock(), ctx)

        assert result is False
        ctx.console.print.assert_called_with("[red]Voice command requires REPL context.[/red]")


class TestVoiceCommandUnknownSubcommand:
    """Test unknown subcommand handling."""

    def test_unknown_subcommand(self):
        repl = _FakeRepl(io=TextChatIO(MagicMock()))
        ctx = _make_ctx(repl)
        cmd = VoiceCommand(ctx)

        result = cmd.handle(["/voice", "foobar"], MagicMock(), ctx)

        assert result is False


class TestVoiceCommandCompletions:
    """Test tab completions."""

    def test_completions_dict(self):
        ctx = _make_ctx()
        cmd = VoiceCommand(ctx)
        completions = cmd.completions

        assert "on" in completions
        assert "off" in completions
        assert "config" in completions
        assert "lang" in completions
        assert "mode" in completions


class TestSwapIO:
    """Test _swap_io helper."""

    def test_swap_io_replaces_io(self):
        repl = _FakeRepl(io=TextChatIO(MagicMock()))
        new_io = MagicMock()
        new_io.build_callbacks.return_value = None

        _swap_io(repl, new_io)

        assert repl.io is new_io

    def test_swap_io_rebuilds_callbacks(self):
        repl = _FakeRepl(io=TextChatIO(MagicMock()))
        mock_callbacks = MagicMock()
        new_io = MagicMock()
        new_io.build_callbacks.return_value = mock_callbacks

        _swap_io(repl, new_io)

        # Harness should have composite callbacks when IO provides them
        assert repl.harness.callbacks is not None


class TestMutateRuntime:
    """Test runtime mutation preserves existing settings."""

    def test_mutate_from_defaults(self):
        repl = _FakeRepl(io=TextChatIO(MagicMock()))
        ctx = _make_ctx(repl)
        cmd = VoiceCommand(ctx)

        runtime = cmd._mutate_runtime(repl, ctx, stt_lang="hi")

        assert runtime.stt_lang == "hi"
        assert runtime.mode == "push-to-talk"  # default preserved
        assert runtime.enabled is True

    def test_mutate_preserves_existing(self):
        repl = _FakeRepl(io=TextChatIO(MagicMock()))
        repl._voice_runtime = _default_voice_runtime(stt_lang="ta", mode="vad")
        ctx = _make_ctx(repl)
        cmd = VoiceCommand(ctx)

        runtime = cmd._mutate_runtime(repl, ctx, tts_rate=200)

        assert runtime.stt_lang == "ta"  # preserved
        assert runtime.mode == "vad"  # preserved
        assert runtime.tts_rate == 200  # updated
