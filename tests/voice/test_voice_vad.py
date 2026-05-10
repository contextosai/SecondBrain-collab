from __future__ import annotations

import numpy as np

from brain.voice.vad import SpeechStateDetector, detect_speech_frames


def test_energy_vad_detects_speech_then_hangover_end() -> None:
    detector = SpeechStateDetector(
        mode="energy",
        energy_threshold=300.0,
        start_trigger_frames=2,
        hangover_frames=3,
    )
    silence = np.zeros(320, dtype=np.int16)
    tone = np.full(320, 2000, dtype=np.int16)

    assert detector.update(silence) is False
    assert detector.update(tone) is False
    assert detector.update(tone) is True
    assert detector.update(silence) is True
    assert detector.update(silence) is True
    assert detector.update(silence) is False


def test_detect_speech_frames_energy_fallback() -> None:
    silence = np.zeros(320, dtype=np.int16)
    tone = np.full(320, 1200, dtype=np.int16)
    assert (
        detect_speech_frames([silence, silence, tone], mode="energy", energy_threshold=300.0)
        is True
    )
    assert detect_speech_frames([silence, silence], mode="energy", energy_threshold=300.0) is False
