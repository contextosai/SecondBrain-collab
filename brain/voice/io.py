"""Voice-aware ChatIO implementation."""

from __future__ import annotations

import difflib
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from rich.console import Console

from brain.agent.callbacks import NullCallbacks
from brain.chat.io import ChatIO
from brain.state import EventLog
from brain.voice.audio import record_until_silence, record_while_space_held, wait_for_space_press
from brain.voice.chunking import TextStreamChunker
from brain.voice.playback import PlaybackController
from brain.voice.runtime import VoiceRuntimeConfig
from brain.voice.stt import SpeechToText
from brain.voice.text_clean import clean_for_tts
from brain.voice.tts import TextToSpeechQueue

# Lazy-loaded LLM voice processing (avoids import-time provider init).
_llm_clean = None


def _get_llm_clean():
    global _llm_clean
    if _llm_clean is None:
        from brain.voice import llm_clean as _mod

        _llm_clean = _mod
    return _llm_clean


class _VoiceStreamCallbacks(NullCallbacks):
    def __init__(self, io: "VoiceIO"):
        self._io = io

    def on_stream_chunk(self, chunk: str) -> None:
        self._io.render_assistant_delta(chunk)


class VoiceIO(ChatIO):
    """Chat IO that records voice input and speaks assistant output."""

    def __init__(
        self,
        *,
        console: Console,
        event_log: EventLog,
        runtime: VoiceRuntimeConfig,
        session_id: str | None = None,
        llm_provider_name: str | None = None,
        llm_model: str | None = None,
    ):
        self.console = console
        self.event_log = event_log
        self.runtime = runtime
        self.session_id = session_id
        self._llm_provider_name = llm_provider_name
        self._llm_model = llm_model
        self._chunker = TextStreamChunker()
        self._barge_lock = threading.Lock()
        self._barge_event = threading.Event()
        self._playback = PlaybackController(event_log=event_log, session_id=session_id)

        # Session-scoped ElevenLabs adapter shared between TTS and STT.
        elevenlabs_adapter = None
        if runtime.tts_provider == "elevenlabs" or runtime.stt_provider == "elevenlabs":
            from brain.voice.elevenlabs import ElevenLabsAdapter

            elevenlabs_adapter = ElevenLabsAdapter(
                voice_id=runtime.tts_voice_id,
                tts_model=runtime.elevenlabs_tts_model,
                output_format=runtime.elevenlabs_output_format,
            )

        self._tts = TextToSpeechQueue(
            provider=runtime.tts_provider,
            voice_id=runtime.tts_voice_id,
            rate=runtime.tts_rate,
            playback=self._playback,
            elevenlabs_adapter=elevenlabs_adapter,
        )
        self._stt = SpeechToText(
            provider=runtime.stt_provider,
            model=runtime.stt_model,
            lang=runtime.stt_lang,
        )

    @property
    def supports_prompt_session(self) -> bool:
        return False

    def read_user_input(self, prompt: str, *, pt_session: Any | None = None) -> str:
        _ = (prompt, pt_session)
        if self.runtime.mode == "push-to-talk":
            return self._push_to_talk_input()
        if self.runtime.mode == "wake-word":
            return self._wait_for_wake_word_then_capture()
        self.console.print("[bold blue]you>[/bold blue] [dim](listening)[/dim]")
        return self._capture_transcript()

    def _push_to_talk_input(self) -> str:
        """Press Space to start recording, press again to stop and transcribe."""
        self._tts.wait_idle(timeout=15.0)
        self.console.print(
            "[bold blue]you>[/bold blue] [dim]Press Space to record, or type a message:[/dim]"
        )
        # Try Space-press recording (POSIX only).
        pressed = wait_for_space_press()
        if not pressed:
            # Ctrl-C / non-POSIX — fall back to typed input.
            return self.console.input("[bold blue]you>[/bold blue] ").strip()

        # Space was pressed — record until next keypress.
        self.console.print("[bold red]● Recording...[/bold red] [dim](press Space to stop)[/dim]")
        fd, raw = tempfile.mkstemp(prefix="sb_ptt_", suffix=".wav")
        os.close(fd)
        wav_path = Path(raw)
        try:
            result = record_while_space_held(
                wav_path,
                on_start=lambda: self._log_event("voice.ptt.start", {}),
                on_stop=lambda dur: self._log_event(
                    "voice.ptt.stop", {"duration_s": round(dur, 2)}
                ),
            )
            duration = result.speech_end_s or 0
            if not result.speech_started:
                self.console.print("[dim](no audio captured)[/dim]")
                return ""
            self.console.print(f"[dim]Transcribing ({duration:.1f}s)...[/dim]")
            try:
                transcript = self._stt.transcribe(wav_path).strip()
            except Exception as exc:
                self.console.print(f"[yellow]STT error: {exc}[/yellow]")
                return ""
            if not transcript:
                return ""
            # Let the user review/edit the transcript before sending.
            return self._edit_transcript(transcript)
        except Exception as exc:
            self.console.print(
                f"[yellow]Voice capture error ({exc}). Falling back to typing.[/yellow]"
            )
            return self.console.input("[bold blue]you>[/bold blue] ").strip()
        finally:
            wav_path.unlink(missing_ok=True)

    def _edit_transcript(self, transcript: str) -> str:
        """Refine transcript via LLM, then show pre-filled for editing."""
        # LLM-powered transcript cleanup (voice-in).
        refined = transcript
        try:
            mod = _get_llm_clean()
            refined = mod.refine_transcript(
                transcript,
                provider_name=self._llm_provider_name,
                model=self._llm_model,
            )
            if refined != transcript:
                self.console.print(f"[dim](refined: {refined})[/dim]")
        except Exception:
            pass  # fall through with original transcript

        try:
            from prompt_toolkit import prompt as pt_prompt
            from prompt_toolkit.formatted_text import HTML

            edited = pt_prompt(
                HTML("<b><ansiblue>you&gt;</ansiblue></b> "),
                default=refined,
            )
            return edited.strip()
        except (ImportError, EOFError, KeyboardInterrupt):
            self.console.print(f"[bold blue]you>[/bold blue] {refined}")
            return refined

    def render_assistant_delta(self, delta: str) -> None:
        if not self.runtime.streaming_speak_enabled:
            return
        for chunk in self._chunker.feed(delta):
            self._emit_tts_chunk(chunk)

    def render_assistant_final(self, text: str, *, streamed: bool) -> None:
        if self.runtime.streaming_speak_enabled:
            # Flush whatever the chunker buffered during streaming deltas.
            remaining = self._chunker.flush()
            if remaining:
                self._emit_tts_chunk(remaining)
            elif not streamed:
                # Not streamed — rewrite full text via LLM for natural speech.
                spoken = self._llm_rewrite_for_speech(text)
                for chunk in self._chunker.feed(spoken):
                    self._emit_tts_chunk(chunk)
                leftover = self._chunker.flush()
                if leftover:
                    self._emit_tts_chunk(leftover)
        else:
            # No streaming TTS — rewrite full response via LLM then speak.
            spoken = self._llm_rewrite_for_speech(text)
            self._emit_tts_chunk(spoken)

    def build_callbacks(self) -> NullCallbacks:
        return _VoiceStreamCallbacks(self)

    def close(self) -> None:
        try:
            self._tts.close()
        finally:
            self._playback.close()

    def _wait_for_wake_word_then_capture(self) -> str:
        wake_word = (self.runtime.wake_word or "").strip()
        self.console.print(f"[dim]Listening for wake word: '{wake_word}'[/dim]")
        while True:
            heard = self._capture_transcript(
                speech_start_timeout_s=2.0,
                silence_stop_ms=400,
                max_record_s=2.0,
                announce=False,
            )
            if not heard:
                continue
            if self._matches_wake_word(heard, wake_word):
                self.console.print("[dim]Wake word detected. Listening for command...[/dim]")
                return self._capture_transcript()

    def _capture_transcript(
        self,
        *,
        speech_start_timeout_s: float = 10.0,
        silence_stop_ms: int | None = None,
        max_record_s: float = 30.0,
        announce: bool = True,
    ) -> str:
        # Wait for any in-progress TTS to finish before opening the mic.
        # Without this, the VAD picks up speaker audio, triggers barge-in,
        # and immediately kills TTS playback (silent feedback loop).
        self._tts.wait_idle(timeout=15.0)

        fd, raw = tempfile.mkstemp(prefix="sb_voice_", suffix=".wav")
        os.close(fd)
        wav_path = Path(raw)
        try:
            try:
                result = record_until_silence(
                    wav_path,
                    vad_mode=self.runtime.vad_mode,
                    speech_start_timeout_s=speech_start_timeout_s,
                    silence_stop_ms=silence_stop_ms or self.runtime.vad_silence_stop_ms,
                    max_record_s=max_record_s,
                    on_speech_start=self._on_speech_start,
                    on_speech_end=self._on_speech_end,
                )
            except Exception as exc:
                self.console.print(
                    f"[yellow]Voice capture unavailable ({exc}). Falling back to typing.[/yellow]"
                )
                return self.console.input("[bold blue]you>[/bold blue] ").strip()

            if not result.speech_started:
                return ""
            try:
                transcript = self._stt.transcribe(wav_path).strip()
            except Exception as exc:
                self.console.print(f"[yellow]STT unavailable ({exc}).[/yellow]")
                return ""
            if transcript and announce:
                self.console.print(f"[dim]you (voice)> {transcript}[/dim]")
            return transcript
        finally:
            wav_path.unlink(missing_ok=True)

    def _on_speech_start(self, elapsed_s: float) -> None:
        self._log_event("voice.vad.speech_start", {"elapsed_ms": int(elapsed_s * 1000)})
        if self.runtime.barge_in_enabled:
            self._trigger_barge_in()

    def _on_speech_end(self, elapsed_s: float) -> None:
        self._log_event("voice.vad.speech_end", {"elapsed_ms": int(elapsed_s * 1000)})

    def _llm_rewrite_for_speech(self, text: str) -> str:
        """Use LLM to rewrite text for natural TTS output, with regex fallback."""
        try:
            mod = _get_llm_clean()
            return mod.rewrite_for_speech(
                text,
                provider_name=self._llm_provider_name,
                model=self._llm_model,
            )
        except Exception:
            return clean_for_tts(text)

    def _emit_tts_chunk(self, text: str) -> None:
        chunk = clean_for_tts(text or "")
        if not chunk:
            return
        self._log_event("tts.chunk.emit", {"chars": len(chunk)})
        self.console.print("[dim]♪ speaking...[/dim]", end="\r")
        self._tts.speak_async(chunk)

    def _trigger_barge_in(self) -> None:
        with self._barge_lock:
            if not self._playback.is_playing():
                return
            self._barge_event.set()
            self._tts.stop()
            self._playback.stop()
            self._log_event("voice.barge_in.triggered", {"mode": self.runtime.mode})
            self._barge_event.clear()

    @staticmethod
    def _matches_wake_word(transcript: str, wake_word: str) -> bool:
        lhs = transcript.strip().lower()
        rhs = wake_word.strip().lower()
        if not lhs or not rhs:
            return False
        if rhs in lhs:
            return True
        score = difflib.SequenceMatcher(a=lhs, b=rhs).ratio()
        return score >= 0.8

    def _log_event(self, event_type: str, outputs: dict[str, Any]) -> None:
        try:
            self.event_log.log_event(
                event_type=event_type,
                actor="voice",
                session_id=self.session_id,
                outputs=outputs,
            )
        except Exception:
            pass
