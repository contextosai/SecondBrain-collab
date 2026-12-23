"""brain.capture — live audio capture + local transcription pipeline.

Primary public API::

    from brain.capture import CaptureConfig, CaptureSession, write_vault_note

Requirements (install the optional extras group)::

    uv pip install secondbrain-os[capture]   # sounddevice + mlx-whisper
    brew install blackhole-2ch            # macOS virtual audio driver

See ``scripts/setup-audio.md`` for the one-time macOS Audio MIDI Setup guide.
"""

from brain.capture.models import CaptureConfig, SessionSummary, TranscriptChunk
from brain.capture.session import CaptureSession
from brain.capture.vault_writer import write_vault_note

__all__ = [
    "CaptureConfig",
    "CaptureSession",
    "SessionSummary",
    "TranscriptChunk",
    "write_vault_note",
]
