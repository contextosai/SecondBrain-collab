from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import yaml

import brain.config as config_module
from brain.config import (
    ContextSettings,
    MapsGroundingSettings,
    ScoringSettings,
    Settings,
    _load_config_payload_with_sources,
    get_settings,
    reset_settings,
    resolve_model,
)


def test_config_facade_public_imports_and_load(tmp_path: Path, monkeypatch) -> None:
    root_config = tmp_path / "config.yaml"
    config_d = tmp_path / "config.d"
    config_d.mkdir()
    imported = config_d / "apple.yaml"
    imported.write_text(
        yaml.safe_dump({"apple": {"enabled": True}}, sort_keys=False), encoding="utf-8"
    )
    root_config.write_text(
        yaml.safe_dump(
            {
                "imports": ["config.d/apple.yaml"],
                "context": {"max_tokens": 12000},
                "control_plane": {"mcp_servers": [{"name": "flights", "enabled": False}]},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    project_dir = tmp_path / ".secondbrain"
    project_dir.mkdir()
    (project_dir / "config.yaml").write_text(
        yaml.safe_dump({"context": {"preserve_recent": 7}}, sort_keys=False),
        encoding="utf-8",
    )

    monkeypatch.setenv("SB_CONFIG", str(root_config))
    reset_settings()

    with patch("brain.config.Path.cwd", return_value=tmp_path):
        settings = Settings.load()
        cached = get_settings()

    assert isinstance(ScoringSettings(), ScoringSettings)
    assert isinstance(ContextSettings(), ContextSettings)
    assert isinstance(MapsGroundingSettings(), MapsGroundingSettings)
    assert settings.context.max_tokens == 12000
    assert settings.context.preserve_recent == 7
    assert settings.control_plane.mcp_servers[0]["name"] == "flights"
    assert settings.control_plane.mcp_servers[0]["enabled"] is False
    assert settings.apple.enabled is True
    assert settings.skills.roots == [tmp_path / "skills"]
    assert cached.context.max_tokens == 12000
    assert resolve_model("fast", settings).startswith("claude-haiku")

    monkeypatch.delenv("SB_CONFIG", raising=False)
    reset_settings()


def test_config_facade_sources_and_mcp_defaults(tmp_path: Path) -> None:
    config_root = tmp_path / "cfg"
    config_root.mkdir()
    config_d = config_root / "config.d"
    config_d.mkdir()

    root_config = config_root / "config.yaml"
    imported = config_d / "apple.yaml"
    root_config.write_text(
        yaml.safe_dump({"imports": ["config.d/apple.yaml"]}, sort_keys=False),
        encoding="utf-8",
    )
    imported.write_text(
        yaml.safe_dump({"apple": {"enabled": True}}, sort_keys=False),
        encoding="utf-8",
    )

    payload, origins = _load_config_payload_with_sources(root_config)
    defaults = config_module._default_control_plane_mcp_servers()
    merged = config_module._merge_mcp_servers(
        defaults,
        [
            {"name": "flights", "enabled": False},
            {"name": "custom", "enabled": True, "transport": "stdio"},
        ],
    )

    default_names = {entry["name"] for entry in defaults}
    merged_by_name = {entry["name"]: entry for entry in merged}

    assert payload["apple"]["enabled"] is True
    assert origins["apple.enabled"] == str(imported)
    assert {"flights", "hotels", "notion_remote", "notion_local"} <= default_names
    assert merged_by_name["flights"]["enabled"] is False
    assert merged_by_name["custom"]["transport"] == "stdio"
