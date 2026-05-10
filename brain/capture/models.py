"""Data contracts for the live audio capture pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone


def utcnow_naive() -> datetime:
    """Return a naive UTC datetime while avoiding deprecated datetime.utcnow()."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


@dataclass
class CaptureConfig:
    """Configuration for a live audio capture session."""

    device_id: int  # sounddevice device ID for BlackHole 2ch
    chunk_seconds: int = 30  # seconds per audio chunk
    sample_rate: int = 16_000  # Hz — Whisper native rate
    model_repo: str = "mlx-community/whisper-base-mlx"  # swappable
    language: str = "en"
    vault_meetings_dir: str = "vault/meetings"

    @staticmethod
    def load_capture_settings() -> dict:
        """Load the raw ``[capture]`` config section from config.toml if present."""
        import tomllib  # stdlib since 3.11
        from pathlib import Path

        cfg_path = Path.home() / ".config" / "secondbrain" / "config.toml"
        if not cfg_path.exists():
            return {}

        try:
            with cfg_path.open("rb") as fh:
                data = tomllib.load(fh)
        except Exception:  # noqa: BLE001 — malformed TOML, carry on with defaults
            return {}

        capture = data.get("capture", {})
        return capture if isinstance(capture, dict) else {}

    @classmethod
    def from_config_file(cls, device_id: int | None = None) -> "CaptureConfig":
        """Build a CaptureConfig from ~/.config/secondbrain/config.toml.

        CLI flags (device_id) override file values.  Missing file → safe defaults.
        """
        toml_capture = cls.load_capture_settings()

        effective_device = device_id if device_id is not None else toml_capture.get("device_id", 0)
        return cls(
            device_id=int(effective_device),
            chunk_seconds=int(toml_capture.get("chunk_seconds", 30)),
            sample_rate=int(toml_capture.get("sample_rate", 16_000)),
            model_repo=str(toml_capture.get("model", "mlx-community/whisper-base-mlx")),
            language=str(toml_capture.get("language", "en")),
            vault_meetings_dir=str(toml_capture.get("vault_meetings_dir", "vault/meetings")),
        )


@dataclass
class TranscriptChunk:
    """A single time-bounded transcription segment."""

    chunk_index: int
    text: str
    captured_at: datetime = field(default_factory=utcnow_naive)
    duration_s: float = 0.0


@dataclass
class SessionSummary:
    """Accumulated output from a completed capture session."""

    session_id: str
    meeting_title: str
    started_at: datetime
    ended_at: datetime
    chunks: list[TranscriptChunk] = field(default_factory=list)

    @property
    def full_transcript(self) -> str:
        """Join all non-empty chunk texts into a single string."""
        return " ".join(c.text for c in self.chunks if c.text.strip())

    @property
    def duration_s(self) -> float:
        return (self.ended_at - self.started_at).total_seconds()
