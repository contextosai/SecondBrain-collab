from __future__ import annotations

import wave
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from brain.antahkarana.indriya.runtime import IndriyaService
from brain.apple.models import (
    AppleMailSearchResult,
    LocalMailMessage,
    LocalReminder,
    MeetingMailBundle,
    ProviderHealth,
)
from brain.config import get_settings, reset_settings
from brain.ingest.capture_store import CaptureStore
from brain.ingest.models import RawCapture, SourceType
from brain.state import EventLog, run_migrations


class _DummyVectorStore:
    def __init__(self) -> None:
        self.added: list = []

    def add_chunks(self, chunks) -> None:
        self.added.extend(chunks)


class _FakeAppleService:
    def __init__(self) -> None:
        self.messages: list[LocalMailMessage] = []
        self.reminders: list[LocalReminder] = []
        self.bundle = MeetingMailBundle(provider="native", summary="no meeting", unread_messages=[])

    def health(self) -> ProviderHealth:
        return ProviderHealth(provider="native", state="ok")

    def find_flagged_mail(self, *, days: int = 7, limit: int = 20, **kwargs):
        return AppleMailSearchResult(
            provider="native",
            messages=self.messages[:limit],
            query="",
            limit=limit,
        )

    def get_next_meeting_and_related_unread_emails(self) -> MeetingMailBundle:
        return self.bundle

    def list_open_reminders(self, *, due_before=None, limit: int = 20, **kwargs):
        rows = self.reminders
        if due_before is not None:
            rows = [item for item in rows if item.due_at is None or item.due_at <= due_before]
        return rows[:limit]


@pytest.fixture(autouse=True)
def _reset_settings_fixture():
    reset_settings()
    yield
    reset_settings()


@pytest.fixture
def indriya_env(tmp_path, monkeypatch):
    state_dir = tmp_path / "state"
    vault_dir = tmp_path / "vault"
    monkeypatch.setenv("SB_CONFIG", str(tmp_path / "missing-config.yaml"))
    monkeypatch.setenv("SB_STATE_DIR", str(state_dir))
    monkeypatch.setenv("SB_VAULT_DIR", str(vault_dir))
    settings = get_settings()
    state_dir.mkdir(parents=True, exist_ok=True)
    for subdir in ("00_inbox", "02_tasks", "03_decisions", "04_meetings"):
        (vault_dir / subdir).mkdir(parents=True, exist_ok=True)
    run_migrations(settings.paths.db_path)
    return settings


def _make_service(settings, apple_service=None) -> IndriyaService:
    return IndriyaService(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        vector_store=_DummyVectorStore(),
        capture_store=CaptureStore(settings.paths.db_path),
        apple_service=apple_service or _FakeAppleService(),
    )


def test_indriya_syncs_default_profiles_and_enable_disable(indriya_env):
    service = _make_service(indriya_env)
    profiles = {item.profile_id: item for item in service.list_sources()}
    assert "files" in profiles
    assert "browser_clip_localhost" in profiles
    assert profiles["files"].enabled is True

    state = service.enable_source("browser_clip_localhost")
    assert state.enabled is True

    state = service.disable_source("browser_clip_localhost")
    assert state.enabled is False


def test_indriya_files_source_processes_vault_inbox_drop(indriya_env):
    service = _make_service(indriya_env)
    dropped = indriya_env.paths.vault / "00_inbox" / "drop-note.md"
    dropped.write_text("# Drop note\nUnique indriya file flow", encoding="utf-8")

    results = service.run_once(source_ids=["files"])

    assert len(results) == 1
    assert results[0].items_seen == 1
    assert results[0].items_ingested == 1
    assert (indriya_env.paths.vault / "00_inbox" / "archive" / "drop-note.md").exists()


def test_indriya_browser_clip_localhost_ingests_payload(indriya_env):
    service = _make_service(indriya_env)
    service.enable_source("browser_clip_localhost", config_overrides={"port": 0})
    service.start_browser_receiver()
    assert service._receiver is not None
    service._receiver.handle_payload(
        {
            "url": "https://example.com/post",
            "title": "Example Post",
            "selection": "Important highlighted text.",
            "note": "keep this",
        }
    )

    results = service.run_once(source_ids=["browser_clip_localhost"])

    recent = CaptureStore(indriya_env.paths.db_path).recent(limit=5)
    assert len(results) == 1
    assert results[0].items_seen == 1
    assert results[0].items_ingested == 1
    assert recent[0].source_type == SourceType.BROWSER_CLIP
    service.stop_browser_receiver()


def test_indriya_apple_reminders_source_stays_separate_from_prana(indriya_env):
    apple = _FakeAppleService()
    apple.reminders = [
        LocalReminder(
            reminder_id="rem_1",
            stable_ref="Inbox/rem_1",
            list_name="Inbox",
            title="Ship Indriya runtime",
            due_at=datetime.now(UTC) + timedelta(days=1),
            completed=False,
            source_mode="native",
        )
    ]
    service = _make_service(indriya_env, apple_service=apple)
    service.enable_source("apple_reminders_due")

    results = service.run_once(source_ids=["apple_reminders_due"])

    task_files = list((indriya_env.paths.vault / "02_tasks").glob("*.md"))
    assert len(results) == 1
    assert results[0].items_ingested == 1
    assert task_files, "expected a task note materialized from the reminder"


def test_indriya_screenshots_source_uses_shared_vision_policy(indriya_env, monkeypatch):
    service = _make_service(indriya_env)
    service.enable_source("screenshots")
    shot_dir = Path(service.store.get("screenshots").config["path"])
    image = shot_dir / "screen-one.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    monkeypatch.setattr(
        "brain.ingest.adapters.media.vision_analyze",
        lambda *args, **kwargs: {"analysis": "UI shows the Indriya setup screen."},
    )

    results = service.run_once(source_ids=["screenshots"])

    recent = CaptureStore(indriya_env.paths.db_path).recent(limit=5)
    assert len(results) == 1
    assert results[0].items_ingested == 1
    assert recent[0].source_type == SourceType.SCREENSHOT


def test_indriya_voice_notes_source_uses_local_transcription(indriya_env, monkeypatch):
    service = _make_service(indriya_env)
    service.enable_source("voice_notes")
    voice_dir = Path(service.store.get("voice_notes").config["path"])
    audio = voice_dir / "memo.wav"
    with wave.open(str(audio), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(b"\x00\x00" * 1600)

    class _Chunk:
        text = "remember to test the browser clipper"

    monkeypatch.setattr(
        "brain.ingest.adapters.media.transcribe_chunk", lambda *args, **kwargs: _Chunk()
    )

    results = service.run_once(source_ids=["voice_notes"])

    recent = CaptureStore(indriya_env.paths.db_path).recent(limit=5)
    assert len(results) == 1
    assert results[0].items_ingested == 1
    assert recent[0].source_type == SourceType.VOICE_NOTE


def test_indriya_recent_context_summarizes_recent_captures(indriya_env):
    service = _make_service(indriya_env)
    store = CaptureStore(indriya_env.paths.db_path)
    store.save(
        RawCapture(
            source_type=SourceType.BROWSER_CLIP,
            title_hint="Gaurav article",
            raw_text="# Browser Clip: Gaurav\nUseful clip content",
            project_hint="indriya",
            people_hint=["gaurav@example.com"],
            tags=["research"],
        )
    )
    store.save(
        RawCapture(
            source_type=SourceType.APPLE_REMINDER,
            title_hint="Follow up with Gaurav",
            raw_text="# Reminder\nFollow up tomorrow",
            project_hint="indriya",
            people_hint=["gaurav@example.com"],
            tags=["task"],
        )
    )

    payload = service.recent_context(hours=24, limit=10)

    assert payload["capture_count"] == 2
    assert payload["source_counts"]["browser_clip"] == 1
    assert payload["source_counts"]["apple_reminder"] == 1
    assert payload["top_projects"][0]["project"] == "indriya"
    assert payload["top_people"][0]["person"] == "gaurav@example.com"


def test_indriya_insights_flags_reminders_and_builds_summary(indriya_env):
    service = _make_service(indriya_env)
    store = CaptureStore(indriya_env.paths.db_path)
    store.save(
        RawCapture(
            source_type=SourceType.APPLE_REMINDER,
            title_hint="Renew domain",
            raw_text="# Reminder\nRenew the domain today",
            tags=["task"],
        )
    )
    store.save(
        RawCapture(
            source_type=SourceType.SCREENSHOT,
            title_hint="Setup screen",
            raw_text="# Screenshot\nIndriya setup is half complete",
        )
    )

    payload = service.insights(hours=24, limit=10)

    assert "recent capture(s)" in payload["summary"]
    assert payload["urgent_items"][0]["source_type"] == "apple_reminder"
    assert payload["highlights"]
