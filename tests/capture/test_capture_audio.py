"""Tests for live capture audio helpers."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import numpy as np

from brain.capture.audio import record_chunk, resample_pcm, signal_metrics
from brain.capture.models import CaptureConfig


def test_signal_metrics_for_silence():
    metrics = signal_metrics(np.zeros(8, dtype=np.float32))
    assert metrics["rms"] == 0.0
    assert metrics["peak"] == 0.0
    assert metrics["rms_dbfs"] == -120.0
    assert metrics["peak_dbfs"] == -120.0


def test_resample_pcm_downsamples():
    pcm = np.array([0.0, 1.0, 2.0, 3.0], dtype=np.float32)
    out = resample_pcm(pcm, 4, 2)
    np.testing.assert_allclose(out, np.array([0.0, 2.0], dtype=np.float32))


def test_record_chunk_downmixes_stereo_input(monkeypatch):
    captured: dict[str, object] = {}

    def query_devices(device_id):
        assert device_id == 4
        return {"max_input_channels": 2, "default_samplerate": 4}

    def rec(frames, samplerate, channels, device, dtype):
        captured["frames"] = frames
        captured["samplerate"] = samplerate
        captured["channels"] = channels
        captured["device"] = device
        captured["dtype"] = dtype
        return np.array(
            [
                [0.0, 1.0],
                [1.0, 0.0],
                [0.25, 0.75],
                [0.75, 0.25],
            ],
            dtype=np.float32,
        )

    fake_sd = SimpleNamespace(query_devices=query_devices, rec=rec, wait=lambda: None)
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    pcm, idx = record_chunk(CaptureConfig(device_id=4, chunk_seconds=1, sample_rate=2), 2)

    assert idx == 2
    assert captured == {
        "frames": 4,
        "samplerate": 4,
        "channels": 2,
        "device": 4,
        "dtype": "float32",
    }
    np.testing.assert_allclose(pcm, np.array([0.5, 0.5], dtype=np.float32))


def test_record_chunk_keeps_single_channel_input(monkeypatch):
    def query_devices(device_id):
        assert device_id == 1
        return {"max_input_channels": 1, "default_samplerate": 8_000}

    def rec(frames, samplerate, channels, device, dtype):
        assert frames == 8_000
        assert samplerate == 8_000
        assert channels == 1
        assert device == 1
        assert dtype == "float32"
        return np.array([[0.1], [0.2], [0.3]], dtype=np.float32)

    fake_sd = SimpleNamespace(query_devices=query_devices, rec=rec, wait=lambda: None)
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    pcm, idx = record_chunk(CaptureConfig(device_id=1, chunk_seconds=1, sample_rate=8_000), 0)

    assert idx == 0
    np.testing.assert_allclose(pcm, np.array([0.1, 0.2, 0.3], dtype=np.float32))
