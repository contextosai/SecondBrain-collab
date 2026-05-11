from __future__ import annotations

import pytest

from brain.capture.audio_monitor import AudioMonitor
from brain.capture.text_extractor import TextExtractor
from brain.models.capture import AudioSegment

pytestmark = [pytest.mark.integration]


class _AudioDB:
    def __init__(self) -> None:
        self.inserted: list[AudioSegment] = []

    def insert_audio_segment(self, segment: AudioSegment) -> None:
        self.inserted.append(segment)


def test_text_extractor_returns_blank_when_accessibility_not_wired() -> None:
    assert TextExtractor().extract_from_accessibility_tree() == ""


def test_text_extractor_returns_blank_when_ocr_is_unavailable(tmp_path, monkeypatch) -> None:
    image_path = tmp_path / "frame.png"
    image_path.write_bytes(b"not-a-real-image")

    def _missing_tesseract(*args, **kwargs):  # noqa: ANN002, ANN003
        raise FileNotFoundError("tesseract")

    monkeypatch.setattr("brain.capture.text_extractor.subprocess.run", _missing_tesseract)

    assert TextExtractor().extract_via_ocr(str(image_path)) == ""


def test_audio_monitor_without_source_does_not_insert_fake_segments() -> None:
    db = _AudioDB()
    monitor = AudioMonitor(db)

    monitor.start()

    assert monitor.running is False
    assert db.inserted == []


def test_audio_monitor_inserts_only_segments_from_configured_source() -> None:
    db = _AudioDB()
    monitor: AudioMonitor

    def _source() -> AudioSegment:
        monitor.running = False
        return AudioSegment(speaker="system", transcript="real transcript")

    monitor = AudioMonitor(db, segment_source=_source, poll_interval_s=0.0)
    monitor.running = True

    monitor._run_loop()

    assert [segment.transcript for segment in db.inserted] == ["real transcript"]
