"""Adapters for screenshot and voice-note ingestion."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

from brain.capture.models import CaptureConfig
from brain.capture.transcriber import transcribe_chunk
from brain.ingest.models import RawCapture, SourceType, UserIntent
from brain.kernel.tools.vision import vision_analyze


_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}


def capture_from_screenshot(
    path: Path,
    *,
    tags: list[str] | None = None,
    project: str | None = None,
    analyze: bool = True,
) -> RawCapture:
    """Create a screenshot capture, optionally enriching with shared vision tooling."""
    resolved = Path(path).resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"Screenshot not found: {resolved}")
    if resolved.suffix.lower() not in _IMAGE_EXTENSIONS:
        raise ValueError(f"Unsupported screenshot format: {resolved.suffix}")

    analysis = None
    if analyze:
        result = vision_analyze(
            str(resolved), question="Summarize the important text and UI in this screenshot."
        )
        analysis = result.get("analysis") if isinstance(result, dict) else None

    lines = [
        f"# Screenshot: {resolved.stem}",
        "",
        f"Source Ref: {resolved}",
        "",
        "## Analysis",
        "",
        (analysis or "No vision analysis available."),
    ]
    capture = RawCapture(
        source_type=SourceType.SCREENSHOT,
        source_ref=str(resolved),
        title_hint=resolved.stem.replace("_", " ").replace("-", " "),
        raw_text="\n".join(lines).strip(),
        attachment_paths=[str(resolved)],
        mime_type=f"image/{resolved.suffix.lower().lstrip('.')}",
        tags=_merge_tags(tags, "screenshot"),
        project_hint=project,
        user_intent=UserIntent.REFERENCE,
        metadata={"vision_analysis": analysis, "original_filename": resolved.name},
    )
    capture.compute_checksum()
    return capture


def capture_from_voice_note(
    path: Path,
    *,
    tags: list[str] | None = None,
    project: str | None = None,
    transcribe: bool = True,
    config: CaptureConfig | None = None,
) -> RawCapture:
    """Create a voice-note capture from a local WAV file."""
    resolved = Path(path).resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"Voice note not found: {resolved}")
    if resolved.suffix.lower() != ".wav":
        raise ValueError("Only .wav voice notes are supported by the local transcription path.")

    transcript = None
    duration_s = 0.0
    if transcribe:
        pcm, sample_rate = _read_wav_pcm(resolved)
        duration_s = len(pcm) / max(sample_rate, 1)
        cfg = config or CaptureConfig(device_id=0)
        cfg.sample_rate = sample_rate
        chunk = transcribe_chunk(
            pcm,
            cfg,
            chunk_index=0,
            duration_s=duration_s,
        )
        transcript = chunk.text

    lines = [
        f"# Voice Note: {resolved.stem}",
        "",
        f"Source Ref: {resolved}",
        f"Duration Seconds: {duration_s:.2f}" if duration_s else "Duration Seconds: -",
        "",
        "## Transcript",
        "",
        transcript or "No transcript available.",
    ]
    capture = RawCapture(
        source_type=SourceType.VOICE_NOTE,
        source_ref=str(resolved),
        title_hint=resolved.stem.replace("_", " ").replace("-", " "),
        raw_text="\n".join(lines).strip(),
        attachment_paths=[str(resolved)],
        mime_type="audio/wav",
        tags=_merge_tags(tags, "voice-note"),
        project_hint=project,
        user_intent=UserIntent.NOTE,
        metadata={"duration_s": duration_s, "transcript_present": bool(transcript)},
    )
    capture.compute_checksum()
    return capture


def _read_wav_pcm(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as handle:
        sample_rate = int(handle.getframerate())
        channels = int(handle.getnchannels())
        sample_width = int(handle.getsampwidth())
        frames = handle.readframes(handle.getnframes())

    if sample_width != 2:
        raise ValueError("Only 16-bit PCM WAV files are supported for local voice-note ingestion.")

    pcm = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        pcm = pcm.reshape(-1, channels).mean(axis=1, dtype=np.float32)
    return pcm, sample_rate


def _merge_tags(tags: list[str] | None, *extra: str) -> list[str]:
    merged = list(tags or [])
    for tag in extra:
        if tag not in merged:
            merged.append(tag)
    return merged
