"""MLX-Whisper transcription wrapper.

Transcribes raw float32 PCM buffers using the mlx-whisper package, which is
optimised for Apple Silicon's Neural Engine and unified memory architecture.

``mlx_whisper`` is imported lazily so that environments without it (CI, unit
tests) can still import ``brain.capture`` and mock this module.
"""

from __future__ import annotations

import numpy as np

from brain.capture.models import CaptureConfig, TranscriptChunk, utcnow_naive


def transcribe_chunk(
    pcm: np.ndarray,
    config: CaptureConfig,
    chunk_index: int,
    duration_s: float,
) -> TranscriptChunk:
    """Transcribe a raw float32 PCM buffer using mlx-whisper.

    Args:
        pcm: Float32 numpy array at config.sample_rate Hz.
        config: Capture configuration (model_repo, language).
        chunk_index: Position of this chunk in the session.
        duration_s: Duration of the recorded audio in seconds.

    Returns:
        TranscriptChunk with the transcribed text and metadata.
    """
    import mlx_whisper  # noqa: PLC0415

    result = mlx_whisper.transcribe(
        pcm,
        path_or_hf_repo=config.model_repo,
        language=config.language,
    )
    return TranscriptChunk(
        chunk_index=chunk_index,
        text=(result.get("text") or "").strip(),
        captured_at=utcnow_naive(),
        duration_s=duration_s,
    )
