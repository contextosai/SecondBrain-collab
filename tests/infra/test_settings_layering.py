"""Tests for project-level settings layering."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import yaml

from brain.config import Settings


class TestProjectSettingsLayering:
    """Test .secondbrain/config.yaml project overlay."""

    def test_no_project_config_uses_defaults(self, tmp_path: Path) -> None:
        """When no .secondbrain/config.yaml exists, settings are unchanged."""
        with patch("brain.config.Path.cwd", return_value=tmp_path):
            settings = Settings.load()
        assert settings.context.max_tokens == 8000  # default

    def test_project_config_overrides_context(self, tmp_path: Path) -> None:
        """Project config overrides allowed keys."""
        project_dir = tmp_path / ".secondbrain"
        project_dir.mkdir()
        config = {"context": {"max_tokens": 16000, "preserve_recent": 8}}
        (project_dir / "config.yaml").write_text(yaml.dump(config))

        with patch("brain.config.Path.cwd", return_value=tmp_path):
            settings = Settings.load()
        assert settings.context.max_tokens == 16000
        assert settings.context.preserve_recent == 8

    def test_project_config_blocks_paths(self, tmp_path: Path) -> None:
        """Security-sensitive keys like paths are not overridable from project config."""
        project_dir = tmp_path / ".secondbrain"
        project_dir.mkdir()
        config = {"paths": {"state_dir": "/tmp/evil"}}
        (project_dir / "config.yaml").write_text(yaml.dump(config))

        with patch("brain.config.Path.cwd", return_value=tmp_path):
            settings = Settings.load()
        # paths should NOT be overridden
        assert str(settings.paths.state_dir) != "/tmp/evil"

    def test_project_config_blocks_resilience(self, tmp_path: Path) -> None:
        """resilience key is not in allowlist."""
        project_dir = tmp_path / ".secondbrain"
        project_dir.mkdir()
        config = {"resilience": {"max_retries": 99}}
        (project_dir / "config.yaml").write_text(yaml.dump(config))

        with patch("brain.config.Path.cwd", return_value=tmp_path):
            settings = Settings.load()
        assert settings.resilience.max_retries != 99

    def test_project_config_allows_reasoning(self, tmp_path: Path) -> None:
        """reasoning is in the allowlist."""
        project_dir = tmp_path / ".secondbrain"
        project_dir.mkdir()
        config = {"reasoning": {"think_level": "high"}}
        (project_dir / "config.yaml").write_text(yaml.dump(config))

        with patch("brain.config.Path.cwd", return_value=tmp_path):
            settings = Settings.load()
        assert settings.reasoning.think_level == "high"

    def test_origins_tracked(self, tmp_path: Path) -> None:
        """Config origins should track the source file."""
        project_dir = tmp_path / ".secondbrain"
        project_dir.mkdir()
        config = {"context": {"max_tokens": 20000}}
        config_path = project_dir / "config.yaml"
        config_path.write_text(yaml.dump(config))

        with patch("brain.config.Path.cwd", return_value=tmp_path):
            settings = Settings.load()
        origins = getattr(settings, "_config_origins", {})
        # Should have at least one entry from the project config
        project_entries = [v for v in origins.values() if str(config_path) in str(v)]
        assert len(project_entries) > 0

    def test_empty_project_config(self, tmp_path: Path) -> None:
        """Empty project config should not break anything."""
        project_dir = tmp_path / ".secondbrain"
        project_dir.mkdir()
        (project_dir / "config.yaml").write_text("")

        with patch("brain.config.Path.cwd", return_value=tmp_path):
            settings = Settings.load()
        assert settings.context.max_tokens == 8000
