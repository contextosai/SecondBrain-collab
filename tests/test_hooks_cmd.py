"""Tests for brain.cli.hooks_cmd — hooks install/uninstall/show."""

from __future__ import annotations

import json
from pathlib import Path


def _settings_path(tmp_path: Path) -> Path:
    return tmp_path / ".claude" / "settings.json"


def test_merge_claude_settings_creates_file(tmp_path, monkeypatch):
    import brain.cli.hooks_cmd as hooks_mod

    settings_path = tmp_path / "settings.json"
    monkeypatch.setattr(hooks_mod, "_CLAUDE_SETTINGS", settings_path)

    hooks_mod._merge_claude_settings({"hooks": {"SessionStart": [{"hooks": []}]}})
    assert settings_path.exists()
    data = json.loads(settings_path.read_text())
    assert "hooks" in data
    assert "SessionStart" in data["hooks"]


def test_merge_preserves_existing_keys(tmp_path, monkeypatch):
    import brain.cli.hooks_cmd as hooks_mod

    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"enabledPlugins": ["foo"], "voiceEnabled": True}), encoding="utf-8"
    )
    monkeypatch.setattr(hooks_mod, "_CLAUDE_SETTINGS", settings_path)

    hooks_mod._merge_claude_settings({"hooks": {"Stop": []}})
    data = json.loads(settings_path.read_text())
    assert data["enabledPlugins"] == ["foo"]
    assert data["voiceEnabled"] is True
    assert "hooks" in data


def test_hooks_json_structure():
    import brain.cli.hooks_cmd as hooks_mod

    hj = hooks_mod._HOOKS_JSON
    assert "SessionStart" in hj
    assert "PreCompact" in hj
    assert "Stop" in hj
    for key, entries in hj.items():
        assert isinstance(entries, list)
        assert entries[0]["hooks"][0]["type"] == "command"


def test_hook_scripts_defined():
    import brain.cli.hooks_cmd as hooks_mod

    for name, content in hooks_mod._HOOK_SCRIPTS.items():
        assert name.endswith(".sh")
        assert "#!/bin/sh" in content
        assert "sb" in content


def test_merge_claude_settings_remove_keys(tmp_path, monkeypatch):
    import brain.cli.hooks_cmd as hooks_mod

    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "SessionStart": [{"cmd": "foo"}],
                    "Stop": [{"cmd": "bar"}],
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(hooks_mod, "_CLAUDE_SETTINGS", settings_path)

    hooks_mod._merge_claude_settings({"hooks": {}}, remove_keys=["SessionStart", "Stop"])
    data = json.loads(settings_path.read_text())
    hooks = data.get("hooks", {})
    assert "SessionStart" not in hooks
    assert "Stop" not in hooks
