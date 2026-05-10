"""Voice runtime config resolution and persistence helpers."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from brain.config import Settings, get_config_path

VoiceMode = Literal["push-to-talk", "vad", "hot-mic", "wake-word"]
VADMode = Literal["webrtcvad", "energy"]


@dataclass(frozen=True)
class VoiceRuntimeConfig:
    """Effective chat voice settings after CLI/config precedence resolution."""

    enabled: bool
    mode: VoiceMode
    wake_word: str | None
    barge_in_enabled: bool
    vad_mode: VADMode
    vad_silence_stop_ms: int
    streaming_speak_enabled: bool
    stt_provider: str
    stt_model: str
    stt_lang: str
    tts_provider: str
    tts_voice_id: str | None
    tts_rate: int
    save_to_config: bool
    elevenlabs_tts_model: str = "eleven_multilingual_v2"
    elevenlabs_output_format: str = "mp3_22050_32"


def resolve_voice_runtime_config(
    settings: Settings,
    *,
    voice_mode: VoiceMode | None,
    vad_mode: VADMode | None,
    vad_silence_stop_ms: int | None,
    stream_speak: bool | None,
    barge_in: bool | None,
    wake_word: str | None,
    voice_config_save: bool | None,
    stt_provider: str | None = None,
    stt_model: str | None = None,
    stt_lang: str | None = None,
    tts_provider: str | None = None,
    tts_voice_id: str | None = None,
    tts_rate: int | None = None,
) -> VoiceRuntimeConfig:
    """Resolve effective voice settings from defaults, config, then CLI overrides.

    Precedence (highest wins): CLI flag → env var (``SB_VOICE_*``) → config
    file → built-in default.

    Auto-upgrade: when ``ELEVENLABS_API_KEY`` is set and the user hasn't
    explicitly chosen a provider (still on defaults ``whisper-cli`` / ``system``),
    automatically upgrade to ElevenLabs for both STT and TTS.
    """

    cfg = settings.voice

    # --- Env var helpers (SB_VOICE_* namespace) ---
    def _env(key: str) -> str | None:
        return os.environ.get(f"SB_VOICE_{key}") or None

    def _env_bool(key: str) -> bool | None:
        v = _env(key)
        if v is None:
            return None
        return v.lower() in ("1", "true", "yes")

    def _env_int(key: str) -> int | None:
        v = _env(key)
        if v is None:
            return None
        return int(v)

    # --- Resolve each setting: CLI > env > config > default ---
    chosen_mode = voice_mode or _env("MODE") or cfg.mode
    chosen_wake_word = wake_word if wake_word is not None else (_env("WAKE_WORD") or cfg.wake_word)
    if wake_word and not voice_mode:
        chosen_mode = "wake-word"

    has_cli_voice_toggle = any(
        (
            voice_mode is not None,
            vad_mode is not None,
            vad_silence_stop_ms is not None,
            stream_speak is not None,
            barge_in is not None,
            wake_word is not None,
            stt_provider is not None,
            stt_model is not None,
            stt_lang is not None,
            tts_provider is not None,
            tts_voice_id is not None,
            tts_rate is not None,
        )
    )
    has_env_voice_toggle = _env("ENABLED") is not None or _env("MODE") is not None
    enabled = bool(cfg.enabled or has_cli_voice_toggle or has_env_voice_toggle)
    env_enabled = _env_bool("ENABLED")
    if env_enabled is not None:
        enabled = env_enabled

    if chosen_mode == "wake-word" and not chosen_wake_word:
        raise ValueError(
            "--voice-mode wake-word requires --wake-word or voice.wake_word in config."
        )

    default_save = get_config_path().exists()
    save_to_config = default_save if voice_config_save is None else bool(voice_config_save)

    # --- Resolve providers: CLI > env > config ---
    resolved_tts_provider = tts_provider or _env("TTS_PROVIDER") or cfg.tts.provider
    resolved_stt_provider = stt_provider or _env("STT_PROVIDER") or cfg.stt.provider

    # Track whether the user explicitly chose a provider (CLI or env).
    tts_explicitly_set = tts_provider is not None or _env("TTS_PROVIDER") is not None
    stt_explicitly_set = stt_provider is not None or _env("STT_PROVIDER") is not None

    # --- Auto-detect ElevenLabs when API key is present ---
    # Only auto-upgrade when the provider is still on its built-in default
    # AND the user didn't explicitly choose it via CLI or env.
    has_elevenlabs_key = bool(os.environ.get("ELEVENLABS_API_KEY"))
    if has_elevenlabs_key and resolved_tts_provider == "system" and not tts_explicitly_set:
        resolved_tts_provider = "elevenlabs"
    if has_elevenlabs_key and resolved_stt_provider == "whisper-cli" and not stt_explicitly_set:
        resolved_stt_provider = "elevenlabs"

    # --- Resolve remaining fields: CLI > env > config ---
    resolved_tts_voice_id = (
        tts_voice_id if tts_voice_id is not None else (_env("TTS_VOICE_ID") or cfg.tts.voice_id)
    )
    resolved_tts_rate = (
        int(tts_rate) if tts_rate is not None else (_env_int("TTS_RATE") or cfg.tts.rate)
    )
    resolved_stt_model = stt_model or _env("STT_MODEL") or cfg.stt.model
    resolved_stt_lang = stt_lang or _env("STT_LANG") or cfg.stt.lang

    resolved_vad_mode = vad_mode or _env("VAD_MODE") or cfg.vad.mode
    resolved_vad_silence_stop_ms = (
        int(vad_silence_stop_ms)
        if vad_silence_stop_ms is not None
        else (_env_int("VAD_SILENCE_STOP_MS") or cfg.vad.silence_stop_ms)
    )

    resolved_barge_in = (
        bool(barge_in)
        if barge_in is not None
        else (_env_bool("BARGE_IN") if _env_bool("BARGE_IN") is not None else cfg.barge_in)
    )

    # When using ElevenLabs and streaming speak isn't explicitly set, enable it
    # for lower latency conversational flow.
    resolved_streaming_speak = (
        bool(stream_speak)
        if stream_speak is not None
        else (
            _env_bool("STREAM_SPEAK")
            if _env_bool("STREAM_SPEAK") is not None
            else cfg.streaming_speak.enabled
        )
    )
    if (
        resolved_tts_provider == "elevenlabs"
        and stream_speak is None
        and _env_bool("STREAM_SPEAK") is None
    ):
        resolved_streaming_speak = True

    # ElevenLabs-specific: CLI has no flags for these, so env > config only
    resolved_11labs_tts_model = _env("ELEVENLABS_MODEL") or cfg.tts.elevenlabs_model
    resolved_11labs_output_fmt = (
        _env("ELEVENLABS_OUTPUT_FORMAT") or cfg.tts.elevenlabs_output_format
    )

    return VoiceRuntimeConfig(
        enabled=enabled,
        mode=chosen_mode,
        wake_word=chosen_wake_word,
        barge_in_enabled=resolved_barge_in,
        vad_mode=resolved_vad_mode,
        vad_silence_stop_ms=resolved_vad_silence_stop_ms,
        streaming_speak_enabled=resolved_streaming_speak,
        stt_provider=resolved_stt_provider,
        stt_model=resolved_stt_model,
        stt_lang=resolved_stt_lang,
        tts_provider=resolved_tts_provider,
        tts_voice_id=resolved_tts_voice_id,
        tts_rate=resolved_tts_rate,
        elevenlabs_tts_model=resolved_11labs_tts_model,
        elevenlabs_output_format=resolved_11labs_output_fmt,
        save_to_config=save_to_config,
    )


def persist_voice_runtime_config(
    settings: Settings,
    runtime: VoiceRuntimeConfig,
    *,
    config_path: Path | None = None,
) -> None:
    """Persist effective voice settings into the standard settings file."""

    apply_voice_runtime_config(settings, runtime)
    settings.save(config_path=config_path)


def apply_voice_runtime_config(
    settings: Settings,
    runtime: VoiceRuntimeConfig,
) -> None:
    """Apply effective voice settings to the in-memory settings object."""

    settings.voice.enabled = runtime.enabled
    settings.voice.mode = runtime.mode
    settings.voice.wake_word = runtime.wake_word
    settings.voice.barge_in = runtime.barge_in_enabled
    settings.voice.vad.mode = runtime.vad_mode
    settings.voice.vad.silence_stop_ms = runtime.vad_silence_stop_ms
    settings.voice.streaming_speak.enabled = runtime.streaming_speak_enabled
    settings.voice.stt.provider = runtime.stt_provider
    settings.voice.stt.model = runtime.stt_model
    settings.voice.stt.lang = runtime.stt_lang
    settings.voice.tts.provider = runtime.tts_provider
    settings.voice.tts.voice_id = runtime.tts_voice_id
    settings.voice.tts.rate = runtime.tts_rate
