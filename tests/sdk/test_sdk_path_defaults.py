from __future__ import annotations

from pathlib import Path

import brain.config as config
from brain.sdk.utils.paths import resolve_state_dir


def test_sdk_resolve_state_dir_uses_config_default(monkeypatch, tmp_path):
    resolved = (tmp_path / "state").resolve()
    monkeypatch.delenv("SB_STATE_DIR", raising=False)
    monkeypatch.setattr(config, "get_state_dir", lambda: resolved)
    assert resolve_state_dir() == resolved


def test_sdk_resolve_state_dir_fallback_is_home_not_repo(monkeypatch):
    monkeypatch.delenv("SB_STATE_DIR", raising=False)

    def _raise() -> Path:
        raise RuntimeError("boom")

    monkeypatch.setattr(config, "get_state_dir", _raise)
    resolved = resolve_state_dir()
    assert resolved == (Path.home() / ".secondbrain" / "state").resolve()
    repo_state = (Path(__file__).resolve().parents[2] / "brain" / "state").resolve()
    assert resolved != repo_state
