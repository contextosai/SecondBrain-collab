"""Microphone frame streaming and VAD-driven utterance recording."""

from __future__ import annotations

import os
import queue
import select
import sys
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Iterator

import numpy as np

from brain.voice.vad import SpeechStateDetector

try:  # pragma: no cover - optional dependency
    import sounddevice as sd  # type: ignore
except Exception:  # pragma: no cover - optional dependency
    sd = None


@dataclass
class RecordResult:
    """Result metadata from VAD-based recording."""

    speech_started: bool
    speech_start_s: float | None
    speech_end_s: float | None
    frame_count: int


def stream_mic_frames(
    sample_rate: int = 16000,
    frame_ms: int = 20,
) -> Iterator[np.ndarray]:
    """Yield mono PCM16 microphone frames as np.int16 arrays."""
    if sd is None:
        raise RuntimeError(
            "sounddevice is unavailable. Install voice extras to enable microphone capture."
        )

    samples_per_frame = int(sample_rate * frame_ms / 1000)
    q: queue.Queue[bytes] = queue.Queue(maxsize=100)

    def _callback(indata, frames, _time_info, _status) -> None:
        _ = frames
        try:
            q.put_nowait(bytes(indata))
        except queue.Full:
            pass

    with sd.RawInputStream(
        samplerate=sample_rate,
        channels=1,
        dtype="int16",
        blocksize=samples_per_frame,
        callback=_callback,
    ):
        while True:
            try:
                raw = q.get(timeout=0.2)
            except queue.Empty:
                continue
            yield np.frombuffer(raw, dtype=np.int16).copy()


def record_until_silence(
    out_wav_path: Path,
    *,
    vad_mode: str = "energy",
    speech_start_timeout_s: float = 10.0,
    silence_stop_ms: int = 900,
    sample_rate: int = 16000,
    frame_ms: int = 20,
    energy_threshold: float = 450.0,
    max_record_s: float = 30.0,
    frames: Iterable[np.ndarray] | None = None,
    on_speech_start: Callable[[float], None] | None = None,
    on_speech_end: Callable[[float], None] | None = None,
) -> RecordResult:
    """Record an utterance once speech starts and stop after trailing silence."""
    frame_iter = (
        iter(frames)
        if frames is not None
        else stream_mic_frames(sample_rate=sample_rate, frame_ms=frame_ms)
    )
    hangover_frames = max(1, int(silence_stop_ms / max(1, frame_ms)))
    detector = SpeechStateDetector(
        mode=vad_mode,
        sample_rate=sample_rate,
        frame_ms=frame_ms,
        energy_threshold=energy_threshold,
        start_trigger_frames=2,
        hangover_frames=hangover_frames,
    )

    out_wav_path.parent.mkdir(parents=True, exist_ok=True)
    start = time.perf_counter()
    speech_start_s: float | None = None
    speech_end_s: float | None = None
    frame_bytes: list[bytes] = []
    in_speech_prev = False
    frame_count = 0

    try:
        for frame in frame_iter:
            frame_count += 1
            elapsed = time.perf_counter() - start
            in_speech = detector.update(frame)
            if in_speech and speech_start_s is None:
                speech_start_s = elapsed
                if on_speech_start is not None:
                    on_speech_start(elapsed)
            if speech_start_s is None and elapsed >= speech_start_timeout_s:
                break
            if speech_start_s is not None:
                frame_bytes.append(np.asarray(frame, dtype=np.int16).tobytes())
                if not in_speech and in_speech_prev:
                    speech_end_s = elapsed
                    if on_speech_end is not None:
                        on_speech_end(elapsed)
                    break
                if elapsed - speech_start_s >= max_record_s:
                    speech_end_s = elapsed
                    if on_speech_end is not None:
                        on_speech_end(elapsed)
                    break
            in_speech_prev = in_speech
    finally:
        maybe_close = getattr(frame_iter, "close", None)
        if callable(maybe_close):
            maybe_close()

    with wave.open(str(out_wav_path), "wb") as wavf:
        wavf.setnchannels(1)
        wavf.setsampwidth(2)  # int16
        wavf.setframerate(sample_rate)
        wavf.writeframes(b"".join(frame_bytes))

    return RecordResult(
        speech_started=speech_start_s is not None,
        speech_start_s=speech_start_s,
        speech_end_s=speech_end_s,
        frame_count=frame_count,
    )


# ---------------------------------------------------------------------------
# Hold-Space-to-record  (push-to-talk via terminal raw mode)
# ---------------------------------------------------------------------------


def _is_space_held(timeout: float = 0.02) -> bool | None:
    """Non-blocking check whether a Space key is currently pressed.

    Returns True if Space detected, False if another key, None if no input.
    Only works on POSIX terminals.
    """
    try:
        import termios
        import tty
    except ImportError:
        return None

    fd = sys.stdin.fileno()
    if not os.isatty(fd):
        return None

    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        ready, _, _ = select.select([fd], [], [], timeout)
        if not ready:
            return None
        ch = os.read(fd, 1)
        return ch == b" "
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def wait_for_space_press(
    prompt_cb: Callable[[], None] | None = None,
    poll_interval: float = 0.05,
) -> bool:
    """Block until the user presses the Space key.

    Returns True when Space is pressed, False on Ctrl-C / EOF / non-POSIX.
    Other keys are silently consumed.
    """
    try:
        import termios
        import tty
    except ImportError:
        return False

    fd = sys.stdin.fileno()
    if not os.isatty(fd):
        return False

    if prompt_cb:
        prompt_cb()

    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        while True:
            ready, _, _ = select.select([fd], [], [], poll_interval)
            if not ready:
                continue
            ch = os.read(fd, 1)
            if ch == b" ":
                return True
            if ch in (b"\x03", b"\x04"):  # Ctrl-C / Ctrl-D
                return False
    except (KeyboardInterrupt, EOFError):
        return False
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def record_while_space_held(
    out_wav_path: Path,
    *,
    sample_rate: int = 16000,
    frame_ms: int = 20,
    max_record_s: float = 60.0,
    min_record_s: float = 0.5,
    on_start: Callable[[], None] | None = None,
    on_stop: Callable[[float], None] | None = None,
) -> RecordResult:
    """Record mic audio after Space press, stop on next keypress.

    The caller must already have detected the initial Space press.
    Recording continues until the user presses any key (Space again,
    Enter, etc.) or ``max_record_s`` elapses.  Key-repeat chars from
    the initial Space press are consumed during ``min_record_s``.
    """
    try:
        import termios
        import tty
    except ImportError:
        return RecordResult(
            speech_started=False, speech_start_s=None, speech_end_s=None, frame_count=0
        )

    if sd is None:
        raise RuntimeError(
            "sounddevice is unavailable. Install voice extras to enable microphone capture."
        )

    samples_per_frame = int(sample_rate * frame_ms / 1000)
    audio_q: queue.Queue[bytes] = queue.Queue(maxsize=200)

    def _audio_cb(indata, frames, _time_info, _status):
        _ = frames
        try:
            audio_q.put_nowait(bytes(indata))
        except queue.Full:
            pass

    fd = sys.stdin.fileno()
    old_term = termios.tcgetattr(fd)
    frame_bytes: list[bytes] = []
    start = time.perf_counter()
    frame_count = 0

    if on_start:
        on_start()

    try:
        tty.setcbreak(fd)
        with sd.RawInputStream(
            samplerate=sample_rate,
            channels=1,
            dtype="int16",
            blocksize=samples_per_frame,
            callback=_audio_cb,
        ):
            while True:
                elapsed = time.perf_counter() - start
                if elapsed >= max_record_s:
                    break

                # Drain audio frames
                while not audio_q.empty():
                    try:
                        raw = audio_q.get_nowait()
                        frame_bytes.append(raw)
                        frame_count += 1
                    except queue.Empty:
                        break

                # Check for keypress to stop recording.
                ready, _, _ = select.select([fd], [], [], 0.05)
                if ready:
                    ch = os.read(fd, 256)  # drain buffer
                    if b"\x03" in ch or b"\x04" in ch:
                        # Ctrl-C / Ctrl-D → stop immediately
                        break
                    if elapsed < min_record_s:
                        # During min_record_s window, consume key-repeat
                        # chars from the initial Space press silently.
                        continue
                    # After min_record_s, any keypress stops recording.
                    break

            # Final drain
            while not audio_q.empty():
                try:
                    raw = audio_q.get_nowait()
                    frame_bytes.append(raw)
                    frame_count += 1
                except queue.Empty:
                    break
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_term)

    end = time.perf_counter()
    duration = end - start

    if on_stop:
        on_stop(duration)

    out_wav_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_wav_path), "wb") as wavf:
        wavf.setnchannels(1)
        wavf.setsampwidth(2)
        wavf.setframerate(sample_rate)
        wavf.writeframes(b"".join(frame_bytes))

    has_audio = len(frame_bytes) > 0 and duration >= min_record_s
    return RecordResult(
        speech_started=has_audio,
        speech_start_s=0.0 if has_audio else None,
        speech_end_s=duration if has_audio else None,
        frame_count=frame_count,
    )
