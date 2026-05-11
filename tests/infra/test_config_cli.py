from __future__ import annotations

import pytest
import yaml
from typer.testing import CliRunner

from brain.cli import app
from brain.config import _load_config_payload_with_sources, reset_settings

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_config_show_displays_imported_file_path(tmp_path, monkeypatch) -> None:
    config_root = tmp_path / "cfg"
    config_root.mkdir(parents=True, exist_ok=True)
    config_d = config_root / "config.d"
    config_d.mkdir(parents=True, exist_ok=True)

    root_config = config_root / "config.yaml"
    apple_config = config_d / "apple.yaml"

    root_config.write_text(
        yaml.safe_dump({"imports": ["config.d/apple.yaml"]}, sort_keys=False),
        encoding="utf-8",
    )
    apple_config.write_text(
        yaml.safe_dump({"apple": {"enabled": True}}, sort_keys=False),
        encoding="utf-8",
    )

    monkeypatch.setenv("SB_CONFIG", str(root_config))
    reset_settings()

    result = runner.invoke(app, ["config", "show"])

    assert result.exit_code == 0, result.output
    assert "Path" in result.output
    assert "apple.enabled" in result.output
    payload, origins = _load_config_payload_with_sources(root_config)
    assert payload["apple"]["enabled"] is True
    assert origins["apple.enabled"] == str(apple_config)

    monkeypatch.delenv("SB_CONFIG", raising=False)
    reset_settings()
