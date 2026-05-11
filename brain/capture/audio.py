"""Chunked audio recorder using sounddevice.

Reads audio from a virtual audio device (e.g. BlackHole 2ch) in fixed-size
chunks and returns raw float32 PCM arrays ready for transcription.

``sounddevice`` is imported lazily inside each function so that environments
without the package (CI, unit tests) can still import ``brain.capture``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from brain.capture.models import CaptureConfig

if TYPE_CHECKING:
    pass


def list_devices() -> list[dict]:
    """Return all available audio input devices.

    Each dict has keys: id, name, max_input_channels, default_samplerate.
    Use this to find the device ID of your BlackHole 2ch virtual driver.
    """
    import sounddevice as sd  # noqa: PLC0415

    return [
        {
            "id": i,
            "name": d["name"],
            "max_input_channels": d["max_input_channels"],
            "default_samplerate": d["default_samplerate"],
        }
        for i, d in enumerate(sd.query_devices())
        if d["max_input_channels"] > 0
    ]


def find_input_device(name_hint: str) -> dict | None:
    """Return the first input device whose name contains ``name_hint``."""
    needle = name_hint.strip().lower()
    if not needle:
        return None

    for device in list_devices():
        if needle in str(device.get("name", "")).lower():
            return device
    return None


def validate_input_device(
    device_id: int,
    *,
    sample_rate: int,
    channels: int = 1,
    dtype: str = "float32",
) -> dict:
    """Validate that an input device exists and can record with the requested format."""
    import sounddevice as sd  # noqa: PLC0415

    try:
        raw = sd.query_devices(device_id)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(
            f"Input device {device_id} was not found. Run `sb listen devices`."
        ) from exc

    device = {
        "id": int(device_id),
        "name": str(raw.get("name", f"device-{device_id}")),
        "max_input_channels": int(raw.get("max_input_channels", 0)),
        "default_samplerate": raw.get("default_samplerate"),
    }
    if device["max_input_channels"] < channels:
        raise ValueError(
            f"Device {device_id} ({device['name']}) only exposes "
            f"{device['max_input_channels']} input channel(s); need {channels}."
        )

    try:
        sd.check_input_settings(
            device=device_id,
            samplerate=sample_rate,
            channels=channels,
            dtype=dtype,
        )
    except Exception as exc:  # noqa: BLE001
        raise ValueError(
            f"Device {device_id} ({device['name']}) cannot record mono {sample_rate} Hz {dtype}: {exc}"  # noqa: E501
        ) from exc

    return device


def signal_metrics(pcm: np.ndarray) -> dict[str, float]:
    """Return RMS/peak metrics for a PCM buffer in linear amplitude and dBFS."""
    arr = np.asarray(pcm, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return {
            "rms": 0.0,
            "peak": 0.0,
            "rms_dbfs": -120.0,
            "peak_dbfs": -120.0,
        }

    rms = float(np.sqrt(np.mean(np.square(arr, dtype=np.float64))))
    peak = float(np.max(np.abs(arr)))

    def _dbfs(value: float) -> float:
        if value <= 1e-12:
            return -120.0
        return float(20.0 * np.log10(min(value, 1.0)))

    return {
        "rms": rms,
        "peak": peak,
        "rms_dbfs": _dbfs(rms),
        "peak_dbfs": _dbfs(peak),
    }


def resample_pcm(pcm: np.ndarray, source_rate: int, target_rate: int) -> np.ndarray:
    """Resample a mono float32 PCM buffer to a target sample rate."""
    arr = np.asarray(pcm, dtype=np.float32).reshape(-1)
    if arr.size == 0 or source_rate == target_rate:
        return arr

    target_frames = max(1, int(round(arr.size * target_rate / source_rate)))
    source_positions = np.arange(arr.size, dtype=np.float32)
    target_positions = np.linspace(0, arr.size, num=target_frames, endpoint=False, dtype=np.float32)
    resampled = np.interp(target_positions, source_positions, arr)
    return np.asarray(resampled, dtype=np.float32)


def record_chunk(config: CaptureConfig, chunk_index: int) -> tuple[np.ndarray, int]:
    """Block for config.chunk_seconds and return (pcm, chunk_index).

    The returned array has shape (n_frames,) and dtype float32 at
    config.sample_rate Hz — the format mlx-whisper expects.
    """
    import sounddevice as sd  # noqa: PLC0415

    device_info = sd.query_devices(config.device_id)
    capture_sample_rate = int(device_info.get("default_samplerate") or config.sample_rate)
    frames = int(config.chunk_seconds * capture_sample_rate)
    capture_channels = 2 if int(device_info.get("max_input_channels", 0)) >= 2 else 1
    recording = sd.rec(
        frames,
        samplerate=capture_sample_rate,
        channels=capture_channels,
        device=config.device_id,
        dtype="float32",
    )
    sd.wait()
    if recording.ndim == 2:
        recording = recording.mean(axis=1, dtype=np.float32)
    pcm = np.squeeze(recording)
    pcm = resample_pcm(pcm, capture_sample_rate, config.sample_rate)
    return pcm, chunk_index
