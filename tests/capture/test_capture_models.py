"""Unit tests for brain.capture.models — no hardware or optional packages needed."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from brain.capture.models import CaptureConfig, SessionSummary, TranscriptChunk

pytestmark = [pytest.mark.slow]


# ---------------------------------------------------------------------------
# CaptureConfig
# ---------------------------------------------------------------------------


class TestCaptureConfig:
    def test_defaults(self):
        cfg = CaptureConfig(device_id=2)
        assert cfg.device_id == 2
        assert cfg.chunk_seconds == 30
        assert cfg.sample_rate == 16_000
        assert cfg.model_repo == "mlx-community/whisper-base-mlx"
        assert cfg.language == "en"
        assert cfg.vault_meetings_dir == "vault/meetings"

    def test_custom_values(self):
        cfg = CaptureConfig(
            device_id=5,
            chunk_seconds=15,
            sample_rate=8_000,
            model_repo="mlx-community/whisper-large-mlx",
            language="hi",
            vault_meetings_dir="vault/calls",
        )
        assert cfg.device_id == 5
        assert cfg.chunk_seconds == 15
        assert cfg.sample_rate == 8_000
        assert cfg.model_repo == "mlx-community/whisper-large-mlx"
        assert cfg.language == "hi"

    def test_from_config_file_no_file(self, tmp_path, monkeypatch):
        """from_config_file should return safe defaults when no config file exists."""
        monkeypatch.setenv("HOME", str(tmp_path))
        cfg = CaptureConfig.from_config_file()
        assert cfg.chunk_seconds == 30
        assert cfg.sample_rate == 16_000
        assert cfg.language == "en"

    def test_from_config_file_device_override(self, tmp_path, monkeypatch):
        """CLI device_id should override file value."""
        monkeypatch.setenv("HOME", str(tmp_path))
        cfg = CaptureConfig.from_config_file(device_id=7)
        assert cfg.device_id == 7

    def test_from_config_file_reads_toml(self, tmp_path, monkeypatch):
        """from_config_file should parse [capture] section from config.toml."""
        monkeypatch.setenv("HOME", str(tmp_path))
        cfg_dir = tmp_path / ".config" / "secondbrain"
        cfg_dir.mkdir(parents=True)
        (cfg_dir / "config.toml").write_text(
            '[capture]\ndevice_id = 3\nchunk_seconds = 10\nlanguage = "hi"\n',
            encoding="utf-8",
        )
        cfg = CaptureConfig.from_config_file()
        assert cfg.device_id == 3
        assert cfg.chunk_seconds == 10
        assert cfg.language == "hi"

    def test_from_config_file_malformed_toml(self, tmp_path, monkeypatch):
        """Malformed TOML should fall back to defaults silently."""
        monkeypatch.setenv("HOME", str(tmp_path))
        cfg_dir = tmp_path / ".config" / "secondbrain"
        cfg_dir.mkdir(parents=True)
        (cfg_dir / "config.toml").write_text("this is not valid toml !!!", encoding="utf-8")
        cfg = CaptureConfig.from_config_file()
        assert cfg.chunk_seconds == 30  # default


# ---------------------------------------------------------------------------
# TranscriptChunk
# ---------------------------------------------------------------------------


class TestTranscriptChunk:
    def test_basic(self):
        chunk = TranscriptChunk(chunk_index=0, text="Hello world")
        assert chunk.chunk_index == 0
        assert chunk.text == "Hello world"
        assert isinstance(chunk.captured_at, datetime)
        assert chunk.duration_s == 0.0

    def test_with_duration(self):
        chunk = TranscriptChunk(chunk_index=2, text="Alice: review this PR.", duration_s=30.0)
        assert chunk.duration_s == 30.0

    def test_empty_text(self):
        chunk = TranscriptChunk(chunk_index=0, text="")
        assert chunk.text == ""

    def test_whitespace_text(self):
        chunk = TranscriptChunk(chunk_index=0, text="   ")
        assert chunk.text.strip() == ""


# ---------------------------------------------------------------------------
# SessionSummary
# ---------------------------------------------------------------------------


class TestSessionSummary:
    def _make_summary(self, chunks: list[TranscriptChunk]) -> SessionSummary:
        start = datetime(2026, 3, 1, 10, 0, 0)
        end = start + timedelta(minutes=5)
        return SessionSummary(
            session_id="cap-abc123",
            meeting_title="Weekly Sync",
            started_at=start,
            ended_at=end,
            chunks=chunks,
        )

    def test_full_transcript_joins_chunks(self):
        chunks = [
            TranscriptChunk(0, "Alice: I'll fix the bug."),
            TranscriptChunk(1, "Bob: Thanks."),
        ]
        s = self._make_summary(chunks)
        assert s.full_transcript == "Alice: I'll fix the bug. Bob: Thanks."

    def test_full_transcript_skips_empty(self):
        chunks = [
            TranscriptChunk(0, "Alice said something."),
            TranscriptChunk(1, ""),
            TranscriptChunk(2, "   "),
            TranscriptChunk(3, "Bob agreed."),
        ]
        s = self._make_summary(chunks)
        assert s.full_transcript == "Alice said something. Bob agreed."

    def test_full_transcript_empty_chunks_list(self):
        s = self._make_summary([])
        assert s.full_transcript == ""

    def test_duration_s(self):
        start = datetime(2026, 3, 1, 10, 0, 0)
        end = start + timedelta(seconds=120)
        s = SessionSummary(
            session_id="cap-xyz",
            meeting_title="Test",
            started_at=start,
            ended_at=end,
        )
        assert s.duration_s == 120.0

    def test_session_id_preserved(self):
        s = self._make_summary([])
        assert s.session_id == "cap-abc123"

    def test_meeting_title_preserved(self):
        s = self._make_summary([])
        assert s.meeting_title == "Weekly Sync"

    def test_single_chunk(self):
        chunks = [TranscriptChunk(0, "Only one chunk.")]
        s = self._make_summary(chunks)
        assert s.full_transcript == "Only one chunk."

    def test_all_whitespace_chunks(self):
        chunks = [TranscriptChunk(i, "  ") for i in range(5)]
        s = self._make_summary(chunks)
        assert s.full_transcript == ""
