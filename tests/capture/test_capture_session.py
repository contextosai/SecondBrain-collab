"""Tests for CaptureSession and vault_writer — no hardware or optional packages needed.

All audio I/O and transcription are replaced with deterministic mocks.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock

import numpy as np

from brain.capture.models import CaptureConfig, SessionSummary, TranscriptChunk
from brain.capture.session import CaptureSession, _new_session_id
from brain.capture.vault_writer import _slugify, write_vault_note


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_config() -> CaptureConfig:
    return CaptureConfig(device_id=0, chunk_seconds=1, sample_rate=16_000)


def _make_recorder(n_chunks: int, session: CaptureSession):
    """Return a recorder that stops the session after n_chunks calls."""
    call_count = [0]
    pcm = np.zeros(16_000, dtype="float32")

    def recorder(config: CaptureConfig, chunk_index: int):
        call_count[0] += 1
        if call_count[0] >= n_chunks:
            session.stop()
        return pcm, chunk_index

    return recorder


def _make_transcriber(texts: list[str]):
    """Return a transcriber that cycles through the given texts."""
    idx = [0]

    def transcriber(pcm, config, chunk_index, duration_s):
        text = texts[idx[0] % len(texts)]
        idx[0] += 1
        return TranscriptChunk(
            chunk_index=chunk_index,
            text=text,
            captured_at=_utcnow_naive(),
            duration_s=duration_s,
        )

    return transcriber


# ---------------------------------------------------------------------------
# _new_session_id
# ---------------------------------------------------------------------------


def test_new_session_id_format():
    sid = _new_session_id()
    assert sid.startswith("cap-")
    assert len(sid) == len("cap-") + 12


def test_new_session_id_unique():
    ids = {_new_session_id() for _ in range(20)}
    assert len(ids) == 20


# ---------------------------------------------------------------------------
# CaptureSession — constructor
# ---------------------------------------------------------------------------


class TestCaptureSessionInit:
    def test_uses_provided_session_id(self):
        cfg = _make_config()
        session = CaptureSession(cfg, session_id="cap-fixed123456")
        assert session.session_id == "cap-fixed123456"

    def test_generates_session_id_when_not_provided(self):
        cfg = _make_config()
        session = CaptureSession(cfg)
        assert session.session_id.startswith("cap-")

    def test_title_stored(self):
        cfg = _make_config()
        session = CaptureSession(cfg, title="Sprint Review")
        assert session.title == "Sprint Review"

    def test_default_title_is_empty(self):
        cfg = _make_config()
        session = CaptureSession(cfg)
        assert session.title == ""

    def test_injected_recorder_used(self):
        cfg = _make_config()
        mock_rec = MagicMock(return_value=(np.zeros(100), 0))
        session = CaptureSession(cfg, _recorder=mock_rec)
        assert session._record_fn is mock_rec

    def test_injected_transcriber_used(self):
        cfg = _make_config()
        mock_tr = MagicMock(return_value=TranscriptChunk(0, "hi"))
        session = CaptureSession(cfg, _transcriber=mock_tr)
        assert session._transcribe_fn is mock_tr


# ---------------------------------------------------------------------------
# CaptureSession — stop / _handle_stop
# ---------------------------------------------------------------------------


class TestCaptureSessionStop:
    def test_stop_sets_running_false(self):
        cfg = _make_config()
        session = CaptureSession(cfg)
        session._running = True
        session.stop()
        assert not session._running

    def test_handle_stop_sets_running_false(self, capsys):
        cfg = _make_config()
        session = CaptureSession(cfg)
        session._running = True
        session._handle_stop()
        assert not session._running


# ---------------------------------------------------------------------------
# CaptureSession — start (mocked)
# ---------------------------------------------------------------------------


class TestCaptureSessionStart:
    def test_returns_session_summary(self):
        cfg = _make_config()
        session = CaptureSession(cfg, title="Test Meeting", session_id="cap-test000001")

        recorder = _make_recorder(n_chunks=2, session=session)
        transcriber = _make_transcriber(["Alice said X.", "Bob said Y."])
        session._record_fn = recorder
        session._transcribe_fn = transcriber

        summary = session.start()

        assert isinstance(summary, SessionSummary)
        assert summary.session_id == "cap-test000001"
        assert summary.meeting_title == "Test Meeting"

    def test_chunks_accumulated(self):
        cfg = _make_config()
        session = CaptureSession(cfg)

        recorder = _make_recorder(n_chunks=3, session=session)
        transcriber = _make_transcriber(["chunk A", "chunk B", "chunk C"])
        session._record_fn = recorder
        session._transcribe_fn = transcriber

        summary = session.start()
        assert len(summary.chunks) == 3
        assert summary.chunks[0].text == "chunk A"
        assert summary.chunks[2].text == "chunk C"

    def test_full_transcript_assembled(self):
        cfg = _make_config()
        session = CaptureSession(cfg)

        recorder = _make_recorder(n_chunks=2, session=session)
        transcriber = _make_transcriber(["Hello.", "World."])
        session._record_fn = recorder
        session._transcribe_fn = transcriber

        summary = session.start()
        assert summary.full_transcript == "Hello. World."

    def test_empty_chunks_skipped_in_transcript(self):
        cfg = _make_config()
        session = CaptureSession(cfg)

        recorder = _make_recorder(n_chunks=3, session=session)
        transcriber = _make_transcriber(["Hello.", "", "World."])
        session._record_fn = recorder
        session._transcribe_fn = transcriber

        summary = session.start()
        assert summary.full_transcript == "Hello. World."

    def test_timestamps_set(self):
        cfg = _make_config()
        session = CaptureSession(cfg)

        recorder = _make_recorder(n_chunks=1, session=session)
        transcriber = _make_transcriber(["text"])
        session._record_fn = recorder
        session._transcribe_fn = transcriber

        before = _utcnow_naive()
        summary = session.start()
        after = _utcnow_naive()

        assert before <= summary.started_at <= after
        assert before <= summary.ended_at <= after
        assert summary.ended_at >= summary.started_at

    def test_single_chunk_session(self):
        cfg = _make_config()
        session = CaptureSession(cfg)

        recorder = _make_recorder(n_chunks=1, session=session)
        transcriber = _make_transcriber(["Just one chunk."])
        session._record_fn = recorder
        session._transcribe_fn = transcriber

        summary = session.start()
        assert len(summary.chunks) == 1
        assert summary.chunks[0].text == "Just one chunk."

    def test_chunk_index_sequential(self):
        cfg = _make_config()
        session = CaptureSession(cfg)

        recorder = _make_recorder(n_chunks=3, session=session)
        transcriber = _make_transcriber(["a", "b", "c"])
        session._record_fn = recorder
        session._transcribe_fn = transcriber

        summary = session.start()
        indices = [c.chunk_index for c in summary.chunks]
        assert indices == [0, 1, 2]

    def test_prints_signal_levels(self, capsys):
        cfg = _make_config()
        session = CaptureSession(cfg)

        recorder = _make_recorder(n_chunks=1, session=session)
        transcriber = _make_transcriber(["clear speech"])
        session._record_fn = recorder
        session._transcribe_fn = transcriber

        session.start()
        captured = capsys.readouterr().out
        assert "rms=" in captured
        assert "peak=" in captured

    def test_warns_on_very_low_signal(self, capsys):
        cfg = _make_config()
        session = CaptureSession(cfg)

        recorder = _make_recorder(n_chunks=1, session=session)
        transcriber = _make_transcriber(["you"])
        session._record_fn = recorder
        session._transcribe_fn = transcriber

        session.start()
        captured = capsys.readouterr().out
        assert "Very low input level" in captured


# ---------------------------------------------------------------------------
# _slugify
# ---------------------------------------------------------------------------


class TestSlugify:
    def test_basic(self):
        assert _slugify("Weekly Sync") == "weekly-sync"

    def test_special_chars_removed(self):
        assert _slugify("Q4 Planning: Goals & OKRs!") == "q4-planning-goals-okrs"

    def test_empty_string(self):
        assert _slugify("") == "untitled"

    def test_max_length(self):
        slug = _slugify("a" * 100)
        assert len(slug) <= 40

    def test_hyphens_collapsed(self):
        assert _slugify("a  b   c") == "a-b-c"

    def test_unicode_stripped(self):
        result = _slugify("Café Meeting")
        assert " " not in result


# ---------------------------------------------------------------------------
# write_vault_note
# ---------------------------------------------------------------------------


def _make_meeting_output():
    """Return a minimal MeetingOutput for testing vault_writer."""
    from brain.meeting.models import (
        ActionItem,
        MeetingFollowUp,
        MeetingOutput,
        MeetingRisk,
        Priority,
        RiskLevel,
    )

    return MeetingOutput(
        meeting_id="m-001",
        meeting_title="Sprint Review",
        action_items=[
            ActionItem(
                description="Fix the login bug",
                owner="Alice",
                due_date="2026-03-08",
                priority=Priority.HIGH,
            )
        ],
        risks=[MeetingRisk(description="Timeline may slip", level=RiskLevel.MEDIUM)],
        follow_ups=[MeetingFollowUp(topic="Schedule deployment call", requested_by="Bob")],
        summary="Team reviewed sprint; login bug is the top priority.",
        participants_detected=["Alice", "Bob"],
        decision_records=[],
        trace_id="trace-abc",
        run_id="run-001",
        latency_ms=42.0,
        context_packs_used=[],
        tool_calls_made=5,
    )


def _make_session_summary() -> SessionSummary:
    start = datetime(2026, 3, 1, 10, 0, 0)
    from datetime import timedelta

    end = start + timedelta(minutes=30)
    return SessionSummary(
        session_id="cap-testwrite001",
        meeting_title="Sprint Review",
        started_at=start,
        ended_at=end,
        chunks=[
            TranscriptChunk(0, "Alice: fix the login bug by Friday."),
            TranscriptChunk(1, "Bob: timeline may slip."),
        ],
    )


class TestWriteVaultNote:
    def test_creates_note_file(self, tmp_path):
        summary = _make_session_summary()
        output = _make_meeting_output()
        path = write_vault_note(summary, output, tmp_path)
        assert path.exists()
        assert path.suffix == ".md"

    def test_creates_transcript_file(self, tmp_path):
        summary = _make_session_summary()
        output = _make_meeting_output()
        write_vault_note(summary, output, tmp_path)
        transcript = tmp_path / "meetings" / "transcripts" / "cap-testwrite001.txt"
        assert transcript.exists()
        assert "Alice" in transcript.read_text()

    def test_note_contains_title(self, tmp_path):
        summary = _make_session_summary()
        output = _make_meeting_output()
        path = write_vault_note(summary, output, tmp_path)
        content = path.read_text()
        assert "Sprint Review" in content

    def test_note_contains_action_items(self, tmp_path):
        summary = _make_session_summary()
        output = _make_meeting_output()
        path = write_vault_note(summary, output, tmp_path)
        content = path.read_text()
        assert "Fix the login bug" in content
        assert "Alice" in content

    def test_note_contains_risks(self, tmp_path):
        summary = _make_session_summary()
        output = _make_meeting_output()
        path = write_vault_note(summary, output, tmp_path)
        content = path.read_text()
        assert "Timeline may slip" in content

    def test_note_contains_follow_ups(self, tmp_path):
        summary = _make_session_summary()
        output = _make_meeting_output()
        path = write_vault_note(summary, output, tmp_path)
        content = path.read_text()
        assert "Schedule deployment call" in content

    def test_note_contains_summary(self, tmp_path):
        summary = _make_session_summary()
        output = _make_meeting_output()
        path = write_vault_note(summary, output, tmp_path)
        content = path.read_text()
        assert "login bug is the top priority" in content

    def test_note_filename_uses_date_slug(self, tmp_path):
        summary = _make_session_summary()
        output = _make_meeting_output()
        path = write_vault_note(summary, output, tmp_path)
        assert path.name.startswith("2026-03-01-")
        assert "sprint-review" in path.name

    def test_note_contains_session_id(self, tmp_path):
        summary = _make_session_summary()
        output = _make_meeting_output()
        path = write_vault_note(summary, output, tmp_path)
        content = path.read_text()
        assert "cap-testwrite001" in content

    def test_meetings_dir_created(self, tmp_path):
        summary = _make_session_summary()
        output = _make_meeting_output()
        write_vault_note(summary, output, tmp_path)
        assert (tmp_path / "meetings").is_dir()
        assert (tmp_path / "meetings" / "transcripts").is_dir()

    def test_no_action_items(self, tmp_path):
        summary = _make_session_summary()
        output = _make_meeting_output()
        output.action_items = []
        path = write_vault_note(summary, output, tmp_path)
        content = path.read_text()
        assert "No action items detected" in content

    def test_no_risks(self, tmp_path):
        summary = _make_session_summary()
        output = _make_meeting_output()
        output.risks = []
        path = write_vault_note(summary, output, tmp_path)
        content = path.read_text()
        assert "No risks detected" in content

    def test_no_follow_ups(self, tmp_path):
        summary = _make_session_summary()
        output = _make_meeting_output()
        output.follow_ups = []
        path = write_vault_note(summary, output, tmp_path)
        content = path.read_text()
        assert "No follow-ups detected" in content

    def test_participants_listed(self, tmp_path):
        summary = _make_session_summary()
        output = _make_meeting_output()
        path = write_vault_note(summary, output, tmp_path)
        content = path.read_text()
        assert "Alice" in content
        assert "Bob" in content
