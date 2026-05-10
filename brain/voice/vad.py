"""Voice activity detection with optional webrtcvad and energy fallback."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import numpy as np

try:  # pragma: no cover - optional dependency
    import webrtcvad as _webrtcvad  # type: ignore
except Exception:  # pragma: no cover - optional dependency
    _webrtcvad = None


def _to_pcm16_frame(frame: np.ndarray | bytes) -> bytes:
    if isinstance(frame, bytes):
        return frame
    return np.asarray(frame, dtype=np.int16).tobytes()


def rms_energy(frame: np.ndarray | bytes) -> float:
    """Compute RMS energy for a PCM16 frame."""
    if isinstance(frame, bytes):
        data = np.frombuffer(frame, dtype=np.int16)
    else:
        data = np.asarray(frame, dtype=np.int16)
    if data.size == 0:
        return 0.0
    samples = data.astype(np.float32)
    return float(np.sqrt(np.mean(samples * samples)))


@dataclass
class SpeechStateDetector:
    """Stateful speech detector with hangover-based speech end."""

    mode: str = "energy"
    sample_rate: int = 16000
    frame_ms: int = 20
    energy_threshold: float = 450.0
    start_trigger_frames: int = 2
    hangover_frames: int = 6
    aggressiveness: int = 2

    def __post_init__(self) -> None:
        self._in_speech = False
        self._speech_run = 0
        self._silence_run = 0
        self._vad = None
        if self.mode == "webrtcvad" and _webrtcvad is not None:
            self._vad = _webrtcvad.Vad(self.aggressiveness)

    @property
    def in_speech(self) -> bool:
        return self._in_speech

    def frame_has_speech(self, frame: np.ndarray | bytes) -> bool:
        if self.mode == "webrtcvad" and self._vad is not None:
            pcm = _to_pcm16_frame(frame)
            try:
                return bool(self._vad.is_speech(pcm, self.sample_rate))
            except Exception:
                pass
        return rms_energy(frame) >= float(self.energy_threshold)

    def update(self, frame: np.ndarray | bytes) -> bool:
        """Update speech state from one frame and return current in_speech."""
        has_speech = self.frame_has_speech(frame)
        if has_speech:
            self._speech_run += 1
            self._silence_run = 0
            if not self._in_speech and self._speech_run >= self.start_trigger_frames:
                self._in_speech = True
        else:
            self._speech_run = 0
            if self._in_speech:
                self._silence_run += 1
                if self._silence_run >= self.hangover_frames:
                    self._in_speech = False
                    self._silence_run = 0
        return self._in_speech


def detect_speech_frames(
    audio_frames: Iterable[np.ndarray | bytes],
    *,
    mode: str = "energy",
    sample_rate: int = 16000,
    frame_ms: int = 20,
    energy_threshold: float = 450.0,
) -> bool:
    """Return True when any frame in the sequence is classified as speech."""
    detector = SpeechStateDetector(
        mode=mode,
        sample_rate=sample_rate,
        frame_ms=frame_ms,
        energy_threshold=energy_threshold,
        start_trigger_frames=1,
        hangover_frames=1,
    )
    return any(detector.frame_has_speech(frame) for frame in audio_frames)
