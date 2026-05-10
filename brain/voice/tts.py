"""Text-to-speech queueing utilities for incremental assistant speech."""

from __future__ import annotations

import queue
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from typing import TYPE_CHECKING

from brain.voice.playback import PlaybackController

if TYPE_CHECKING:
    from brain.voice.elevenlabs import ElevenLabsAdapter


class TextToSpeechQueue:
    """Serialize TTS chunks and play them asynchronously."""

    def __init__(
        self,
        *,
        provider: str,
        voice_id: str | None,
        rate: int,
        playback: PlaybackController,
        elevenlabs_adapter: "ElevenLabsAdapter | None" = None,
    ):
        self.provider = provider
        self.voice_id = voice_id
        self.rate = rate
        self.playback = playback
        self._elevenlabs = elevenlabs_adapter
        self._queue: queue.Queue[str] = queue.Queue()
        self._closed = threading.Event()
        self._idle = threading.Event()
        self._idle.set()  # starts idle
        self._generation = 0
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def speak_async(self, text: str) -> None:
        payload = (text or "").strip()
        if not payload:
            return
        self._idle.clear()
        self._queue.put(payload)

    def wait_idle(self, timeout: float = 10.0) -> bool:
        """Block until the TTS queue is empty and playback has finished.

        Returns True if idle was reached within timeout, False otherwise.
        """
        return self._idle.wait(timeout=timeout)

    def is_idle(self) -> bool:
        return self._idle.is_set()

    def stop(self) -> None:
        with self._lock:
            self._generation += 1
        self.playback.stop()
        self._drain_queue()
        self._idle.set()

    def close(self) -> None:
        self._closed.set()
        self.stop()
        self._thread.join(timeout=0.5)

    def _run(self) -> None:
        while not self._closed.is_set():
            try:
                text = self._queue.get(timeout=0.1)
            except queue.Empty:
                if self._queue.empty() and not self.playback.is_playing():
                    self._idle.set()
                continue
            with self._lock:
                generation = self._generation
            if generation != self._generation:
                if self._queue.empty():
                    self._idle.set()
                continue
            try:
                audio_path = self._synthesize_to_file(text)
            except Exception:
                if self._queue.empty():
                    self._idle.set()
                continue
            if audio_path is None:
                if self._queue.empty():
                    self._idle.set()
                continue
            try:
                with self._lock:
                    if generation != self._generation:
                        continue
                self.playback.play(audio_path)
                while self.playback.is_playing() and not self._closed.is_set():
                    with self._lock:
                        if generation != self._generation:
                            self.playback.stop()
                            break
                    time.sleep(0.02)
            finally:
                try:
                    audio_path.unlink(missing_ok=True)
                except Exception:
                    pass
            if self._queue.empty() and not self.playback.is_playing():
                self._idle.set()

    def _synthesize_to_file(self, text: str) -> Path | None:
        provider = (self.provider or "").strip().lower()
        if provider in {"", "none", "disabled"}:
            return None
        if provider in {"system", "say", "espeak"}:
            self._synthesize_system(text)
            return None  # already spoken synchronously
        if provider == "pyttsx3":
            return self._synthesize_pyttsx3(text)
        if provider == "elevenlabs":
            return self._synthesize_elevenlabs(text)
        raise RuntimeError(f"Unsupported TTS provider: {self.provider}")

    def _synthesize_system(self, text: str) -> None:
        # Speak directly — no intermediate file, no afplay subprocess.
        # `say` / `espeak` block until audio finishes, which is correct for
        # sequential TTS chunks.  Returning None tells _run to skip the
        # PlaybackController step entirely.
        if shutil.which("say"):
            cmd = ["say", "-r", str(self.rate)]
            if self.voice_id:
                cmd.extend(["-v", self.voice_id])
            cmd.append(text)
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603
            return
        if shutil.which("espeak"):
            cmd = ["espeak", "-s", str(self.rate)]
            if self.voice_id:
                cmd.extend(["-v", self.voice_id])
            cmd.append(text)
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603
            return
        raise RuntimeError("No local system TTS binary found (say/espeak).")

    def _synthesize_pyttsx3(self, text: str) -> Path:
        try:
            import pyttsx3  # type: ignore
        except Exception as exc:  # pragma: no cover - optional path
            raise RuntimeError("pyttsx3 is unavailable.") from exc
        fd, raw = tempfile.mkstemp(prefix="sb_tts_", suffix=".wav")
        Path(raw).unlink(missing_ok=True)
        out = Path(raw)
        engine = pyttsx3.init()
        try:
            engine.setProperty("rate", self.rate)
            if self.voice_id:
                engine.setProperty("voice", self.voice_id)
            engine.save_to_file(text, str(out))
            engine.runAndWait()
        finally:
            engine.stop()
        return out

    def _synthesize_elevenlabs(self, text: str) -> Path:
        if self._elevenlabs is None:
            from brain.voice.elevenlabs import ElevenLabsAdapter

            self._elevenlabs = ElevenLabsAdapter(voice_id=self.voice_id)
        return self._elevenlabs.synthesize_to_file(text)

    def _drain_queue(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return
