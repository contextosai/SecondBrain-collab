"""Tests for ``sb listen`` device selection and validation behavior."""

from __future__ import annotations

import sys
from datetime import datetime, timezone

import pytest
from typer.testing import CliRunner

import brain.capture as capture_module
from brain.capture.models import SessionSummary
from brain.cli import app
from brain.config import reset_settings

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class _SilentSession:
    def __init__(self, config, title: str = "", session_id: str = "") -> None:
        self.config = config
        self.title = title
        self.session_id = session_id

    def start(self) -> SessionSummary:
        now = _utcnow_naive()
        return SessionSummary(
            session_id="cap-testlisten",
            meeting_title=self.title,
            started_at=now,
            ended_at=now,
            chunks=[],
        )


@pytest.fixture(autouse=True)
def _reset_settings():
    reset_settings()
    yield
    reset_settings()


@pytest.fixture
def listen_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setitem(sys.modules, "sounddevice", object())
    monkeypatch.setitem(sys.modules, "mlx_whisper", object())
    return tmp_path


class TestListenStart:
    def test_auto_selects_blackhole_when_not_configured(self, listen_env, monkeypatch):
        monkeypatch.setattr(capture_module, "CaptureSession", _SilentSession)
        monkeypatch.setattr(
            "brain.capture.audio.find_input_device",
            lambda _: {
                "id": 7,
                "name": "BlackHole 2ch",
                "max_input_channels": 2,
                "default_samplerate": 48_000,
            },
        )
        monkeypatch.setattr(
            "brain.capture.audio.validate_input_device",
            lambda device_id, **_: {
                "id": device_id,
                "name": "BlackHole 2ch",
                "max_input_channels": 2,
                "default_samplerate": 48_000,
            },
        )

        result = runner.invoke(app, ["listen", "start", "--title", "Zoom Sync"])

        assert result.exit_code == 0, result.output
        assert "Auto-selected BlackHole input device 7" in result.output
        assert "device=7 (BlackHole 2ch)" in result.output
        assert "No speech detected" in result.output

    def test_fails_fast_for_invalid_device(self, listen_env, monkeypatch):
        monkeypatch.setattr(
            "brain.capture.audio.validate_input_device",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                ValueError("Input device 99 was not found. Run `sb listen devices`.")
            ),
        )

        result = runner.invoke(app, ["listen", "start", "--device", "99", "--title", "Broken"])

        assert result.exit_code == 1, result.output
        assert "Input device 99 was not found" in result.output

    def test_warns_when_using_non_blackhole_input(self, listen_env, monkeypatch):
        monkeypatch.setattr(capture_module, "CaptureSession", _SilentSession)
        monkeypatch.setattr("brain.capture.audio.find_input_device", lambda _: None)
        monkeypatch.setattr(
            "brain.capture.audio.validate_input_device",
            lambda device_id, **_: {
                "id": device_id,
                "name": "MacBook Pro Microphone",
                "max_input_channels": 1,
                "default_samplerate": 48_000,
            },
        )

        result = runner.invoke(app, ["listen", "start", "--device", "0", "--title", "Mic Input"])

        assert result.exit_code == 0, result.output
        assert "Using input device 0 (MacBook Pro Microphone)." in result.output
        assert "route the app's speaker output through a Multi-Output Device" in result.output
