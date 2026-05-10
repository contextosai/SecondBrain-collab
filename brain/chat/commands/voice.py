"""``/voice`` slash command — toggle voice mode and configure dictation settings mid-session."""

from __future__ import annotations

from dataclasses import asdict, replace
from typing import Any

from .base import CommandContext


class VoiceCommand:
    """Toggle voice input/output and configure dictation settings in-session.

    Usage:
        /voice              — toggle voice on/off
        /voice on           — enable voice mode
        /voice off          — disable voice mode
        /voice config       — show current voice config
        /voice lang <code>  — set dictation language (e.g. en, hi, ta)
        /voice mode <mode>  — set voice mode (push-to-talk|vad|hot-mic|wake-word)
        /voice vad <engine> — set VAD engine (webrtcvad|energy)
        /voice tts <prov>   — set TTS provider (system|pyttsx3|elevenlabs)
        /voice stt <prov>   — set STT provider (whisper-cli|whisper|openai|elevenlabs)
        /voice rate <n>     — set TTS speaking rate (60-450)
        /voice barge-in on|off — toggle barge-in
        /voice stream-speak on|off — toggle streaming TTS
    """

    name = "voice"
    aliases: tuple[str, ...] = ("v",)
    help_text = "/voice [on|off|config|lang|mode|vad|tts|stt|rate|barge-in|stream-speak]"

    _VALID_MODES = {"push-to-talk", "vad", "hot-mic", "wake-word"}
    _VALID_VAD = {"webrtcvad", "energy"}
    _VALID_TTS = {"system", "pyttsx3", "elevenlabs"}
    _VALID_STT = {"whisper-cli", "whisper", "openai", "elevenlabs"}
    _ON_OFF = {"on": True, "off": False}

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "on": None,
            "off": None,
            "config": None,
            "lang": None,
            "mode": {m: None for m in self._VALID_MODES},
            "vad": {v: None for v in self._VALID_VAD},
            "tts": {provider: None for provider in sorted(self._VALID_TTS)},
            "stt": {provider: None for provider in sorted(self._VALID_STT)},
            "rate": None,
            "barge-in": {"on": None, "off": None},
            "stream-speak": {"on": None, "off": None},
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        repl = getattr(ctx, "repl", None)
        if repl is None:
            ctx.console.print("[red]Voice command requires REPL context.[/red]")
            return False

        # No subcommand → toggle
        if len(tokens) == 1:
            return self._toggle(repl, ctx)

        sub = tokens[1].lower()

        if sub == "on":
            return self._enable(repl, ctx)
        if sub == "off":
            return self._disable(repl, ctx)
        if sub == "config":
            return self._show_config(repl, ctx)
        if sub == "lang" and len(tokens) >= 3:
            return self._set_lang(repl, ctx, tokens[2])
        if sub == "mode" and len(tokens) >= 3:
            return self._set_mode(repl, ctx, tokens[2])
        if sub == "vad" and len(tokens) >= 3:
            return self._set_vad(repl, ctx, tokens[2])
        if sub == "tts" and len(tokens) >= 3:
            return self._set_tts_provider(repl, ctx, tokens[2])
        if sub == "stt" and len(tokens) >= 3:
            return self._set_stt_provider(repl, ctx, tokens[2])
        if sub == "rate" and len(tokens) >= 3:
            return self._set_rate(repl, ctx, tokens[2])
        if sub == "barge-in" and len(tokens) >= 3:
            return self._set_bool_field(repl, ctx, "barge_in_enabled", tokens[2], "Barge-in")
        if sub == "stream-speak" and len(tokens) >= 3:
            return self._set_bool_field(
                repl, ctx, "streaming_speak_enabled", tokens[2], "Stream-speak"
            )

        ctx.console.print(f"[red]Unknown voice subcommand:[/red] {sub}")
        ctx.console.print(f"[dim]{self.help_text}[/dim]")
        return False

    # ------------------------------------------------------------------ #
    # Core toggle / enable / disable
    # ------------------------------------------------------------------ #

    def _is_voice_active(self, repl: Any) -> bool:
        return repl.io.__class__.__name__ == "VoiceIO"

    def _toggle(self, repl: Any, ctx: CommandContext) -> bool:
        if self._is_voice_active(repl):
            return self._disable(repl, ctx)
        return self._enable(repl, ctx)

    def _enable(self, repl: Any, ctx: CommandContext) -> bool:
        if self._is_voice_active(repl):
            ctx.console.print("Voice mode already enabled.")
            return False

        from brain.voice.io import VoiceIO
        from brain.voice.runtime import apply_voice_runtime_config

        runtime = self._resolve_runtime(repl, ctx, enabled=True)
        # Default to push-to-talk (hold Space) unless the user explicitly
        # chose a different mode via /voice mode <x> in this session.
        if not hasattr(repl, "_voice_mode_explicit") and runtime.mode != "push-to-talk":
            runtime = replace(runtime, mode="push-to-talk")
        apply_voice_runtime_config(ctx.settings, runtime)

        # Store runtime on repl for config mutations
        repl._voice_runtime = runtime

        voice_io = VoiceIO(
            console=ctx.console,
            event_log=ctx.event_log,
            runtime=runtime,
            llm_provider_name=getattr(ctx.settings, "chat", None)
            and ctx.settings.chat.default_provider,
            llm_model=getattr(ctx.settings, "chat", None) and ctx.settings.chat.default_model,
        )
        _swap_io(repl, voice_io)

        lang = runtime.stt_lang
        ctx.console.print(
            f"Voice mode enabled. Hold Space to record. "
            f"Dictation language: {lang} (/voice config to change)."
        )
        return False

    def _disable(self, repl: Any, ctx: CommandContext) -> bool:
        if not self._is_voice_active(repl):
            ctx.console.print("Voice mode already disabled.")
            return False

        from brain.chat.io import TextChatIO
        from brain.voice.runtime import apply_voice_runtime_config

        old_io = repl.io
        text_io = TextChatIO(ctx.console)
        _swap_io(repl, text_io)
        try:
            old_io.close()
        except Exception:
            pass
        runtime = getattr(repl, "_voice_runtime", None)
        if runtime is not None:
            runtime = replace(runtime, enabled=False)
            repl._voice_runtime = runtime
            apply_voice_runtime_config(ctx.settings, runtime)
        else:
            ctx.settings.voice.enabled = False

        ctx.console.print("Voice mode disabled.")
        return False

    # ------------------------------------------------------------------ #
    # Show config
    # ------------------------------------------------------------------ #

    def _show_config(self, repl: Any, ctx: CommandContext) -> bool:
        from rich.table import Table

        runtime = getattr(repl, "_voice_runtime", None)
        active = self._is_voice_active(repl)

        tbl = Table(title="Voice Configuration", show_header=False, expand=False)
        tbl.add_column("Setting", style="bold")
        tbl.add_column("Value")

        tbl.add_row("Status", "[green]enabled[/green]" if active else "[dim]disabled[/dim]")

        if runtime:
            tbl.add_row("Voice mode", runtime.mode)
            tbl.add_row("Dictation language", runtime.stt_lang)
            tbl.add_row("STT provider", runtime.stt_provider)
            tbl.add_row("STT model", runtime.stt_model)
            tbl.add_row("TTS provider", runtime.tts_provider)
            tbl.add_row("TTS voice", runtime.tts_voice_id or "(default)")
            tbl.add_row("TTS rate", str(runtime.tts_rate))
            tbl.add_row("VAD engine", runtime.vad_mode)
            tbl.add_row("VAD silence stop", f"{runtime.vad_silence_stop_ms}ms")
            tbl.add_row("Stream speak", str(runtime.streaming_speak_enabled))
            tbl.add_row("Barge-in", str(runtime.barge_in_enabled))
        else:
            cfg = ctx.settings.voice
            tbl.add_row("Voice mode", cfg.mode)
            tbl.add_row("Dictation language", cfg.stt.lang)
            tbl.add_row("STT provider", cfg.stt.provider)
            tbl.add_row("STT model", cfg.stt.model)
            tbl.add_row("TTS provider", cfg.tts.provider)
            tbl.add_row("TTS rate", str(cfg.tts.rate))
            tbl.add_row("VAD engine", cfg.vad.mode)

        ctx.console.print(tbl)
        return False

    # ------------------------------------------------------------------ #
    # Individual setting mutations
    # ------------------------------------------------------------------ #

    def _set_lang(self, repl: Any, ctx: CommandContext, lang: str) -> bool:
        runtime = self._mutate_runtime(repl, ctx, stt_lang=lang)
        if runtime is None:
            return False
        ctx.console.print(f"Dictation language set to: {lang}")
        if self._is_voice_active(repl):
            self._rebuild_voice_io(repl, ctx, runtime)
        return False

    def _set_mode(self, repl: Any, ctx: CommandContext, mode: str) -> bool:
        if mode not in self._VALID_MODES:
            ctx.console.print(
                f"[red]Invalid mode.[/red] Choose: {', '.join(sorted(self._VALID_MODES))}"
            )
            return False
        runtime = self._mutate_runtime(repl, ctx, voice_mode=mode)
        if runtime is None:
            return False
        repl._voice_mode_explicit = True
        ctx.console.print(f"Voice mode set to: {mode}")
        if self._is_voice_active(repl):
            self._rebuild_voice_io(repl, ctx, runtime)
        return False

    def _set_vad(self, repl: Any, ctx: CommandContext, engine: str) -> bool:
        if engine not in self._VALID_VAD:
            ctx.console.print(
                f"[red]Invalid VAD engine.[/red] Choose: {', '.join(sorted(self._VALID_VAD))}"
            )
            return False
        runtime = self._mutate_runtime(repl, ctx, vad_mode=engine)
        if runtime is None:
            return False
        ctx.console.print(f"VAD engine set to: {engine}")
        if self._is_voice_active(repl):
            self._rebuild_voice_io(repl, ctx, runtime)
        return False

    def _set_tts_provider(self, repl: Any, ctx: CommandContext, provider: str) -> bool:
        if provider not in self._VALID_TTS:
            ctx.console.print(
                f"[red]Invalid TTS provider.[/red] Choose: {', '.join(sorted(self._VALID_TTS))}"
            )
            return False
        runtime = self._mutate_runtime(repl, ctx, tts_provider=provider)
        if runtime is None:
            return False
        ctx.console.print(f"TTS provider set to: {provider}")
        if self._is_voice_active(repl):
            self._rebuild_voice_io(repl, ctx, runtime)
        return False

    def _set_stt_provider(self, repl: Any, ctx: CommandContext, provider: str) -> bool:
        if provider not in self._VALID_STT:
            ctx.console.print(
                f"[red]Invalid STT provider.[/red] Choose: {', '.join(sorted(self._VALID_STT))}"
            )
            return False
        runtime = self._mutate_runtime(repl, ctx, stt_provider=provider)
        if runtime is None:
            return False
        ctx.console.print(f"STT provider set to: {provider}")
        if self._is_voice_active(repl):
            self._rebuild_voice_io(repl, ctx, runtime)
        return False

    def _set_rate(self, repl: Any, ctx: CommandContext, rate_str: str) -> bool:
        try:
            rate = int(rate_str)
        except ValueError:
            ctx.console.print("[red]Rate must be an integer (60-450).[/red]")
            return False
        if rate < 60 or rate > 450:
            ctx.console.print("[red]Rate must be between 60 and 450.[/red]")
            return False
        runtime = self._mutate_runtime(repl, ctx, tts_rate=rate)
        if runtime is None:
            return False
        ctx.console.print(f"TTS rate set to: {rate}")
        if self._is_voice_active(repl):
            self._rebuild_voice_io(repl, ctx, runtime)
        return False

    def _set_bool_field(
        self, repl: Any, ctx: CommandContext, field: str, value: str, label: str
    ) -> bool:
        if value.lower() not in self._ON_OFF:
            ctx.console.print(f"[red]Usage:[/red] /voice {label.lower()} on|off")
            return False
        kwargs = {}
        if field == "barge_in_enabled":
            kwargs["barge_in"] = self._ON_OFF[value.lower()]
        elif field == "streaming_speak_enabled":
            kwargs["stream_speak"] = self._ON_OFF[value.lower()]
        runtime = self._mutate_runtime(repl, ctx, **kwargs)
        if runtime is None:
            return False
        ctx.console.print(f"{label} {'enabled' if self._ON_OFF[value.lower()] else 'disabled'}.")
        if self._is_voice_active(repl):
            self._rebuild_voice_io(repl, ctx, runtime)
        return False

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    def _resolve_runtime(self, repl: Any, ctx: CommandContext, *, enabled: bool) -> Any:
        from brain.voice.runtime import resolve_voice_runtime_config

        existing = getattr(repl, "_voice_runtime", None)
        if existing is not None:
            return replace(existing, enabled=enabled)
        return resolve_voice_runtime_config(
            ctx.settings,
            voice_mode=ctx.settings.voice.mode,
            vad_mode=ctx.settings.voice.vad.mode,
            vad_silence_stop_ms=ctx.settings.voice.vad.silence_stop_ms,
            stream_speak=ctx.settings.voice.streaming_speak.enabled,
            barge_in=ctx.settings.voice.barge_in,
            wake_word=ctx.settings.voice.wake_word,
            voice_config_save=None,
            stt_provider=ctx.settings.voice.stt.provider,
            stt_model=ctx.settings.voice.stt.model,
            stt_lang=ctx.settings.voice.stt.lang,
            tts_provider=ctx.settings.voice.tts.provider,
            tts_voice_id=ctx.settings.voice.tts.voice_id,
            tts_rate=ctx.settings.voice.tts.rate,
        )

    def _mutate_runtime(self, repl: Any, ctx: CommandContext, **overrides: Any) -> Any:
        """Create a new VoiceRuntimeConfig with overrides applied."""
        from brain.voice.runtime import VoiceRuntimeConfig, apply_voice_runtime_config

        base = asdict(self._resolve_runtime(repl, ctx, enabled=True))

        # Map user-facing kwarg names to VoiceRuntimeConfig fields
        field_map = {
            "voice_mode": "mode",
            "vad_mode": "vad_mode",
            "barge_in": "barge_in_enabled",
            "stream_speak": "streaming_speak_enabled",
            "stt_lang": "stt_lang",
            "stt_provider": "stt_provider",
            "stt_model": "stt_model",
            "tts_provider": "tts_provider",
            "tts_voice_id": "tts_voice_id",
            "tts_rate": "tts_rate",
        }

        for k, v in overrides.items():
            mapped = field_map.get(k, k)
            base[mapped] = v

        base["enabled"] = True
        runtime = VoiceRuntimeConfig(**base)
        repl._voice_runtime = runtime
        apply_voice_runtime_config(ctx.settings, runtime)
        return runtime

    def _rebuild_voice_io(self, repl: Any, ctx: CommandContext, runtime: Any) -> None:
        """Tear down old VoiceIO and build a new one with updated runtime."""
        from brain.voice.io import VoiceIO

        old_io = repl.io
        new_io = VoiceIO(
            console=ctx.console,
            event_log=ctx.event_log,
            runtime=runtime,
            llm_provider_name=getattr(ctx.settings, "chat", None)
            and ctx.settings.chat.default_provider,
            llm_model=getattr(ctx.settings, "chat", None) and ctx.settings.chat.default_model,
        )
        _swap_io(repl, new_io)
        try:
            old_io.close()
        except Exception:
            pass


def _swap_io(repl: Any, new_io: Any) -> None:
    """Replace the REPL's IO layer and rebuild the harness callback chain."""
    from brain.agent.callbacks import CompositeCallbacks, TerminalCallbacks
    from brain.orchestrator.approvals import ApprovalStore

    repl.io = new_io

    # Rebuild callback chain: terminal callbacks + IO callbacks
    callback_chain = []
    callback_chain.append(
        TerminalCallbacks(
            console=repl.console,
            show_tool_calls=True,
            show_thinking=False,
            show_reflection=False,
            settings=repl.settings,
            approval_store=ApprovalStore(repl.settings.paths.db_path),
        )
    )
    io_callbacks = new_io.build_callbacks()
    if io_callbacks is not None:
        callback_chain.append(io_callbacks)

    repl.harness.callbacks = (
        callback_chain[0] if len(callback_chain) == 1 else CompositeCallbacks(callback_chain)
    )
