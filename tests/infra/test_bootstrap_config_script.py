from __future__ import annotations
import pytest

import subprocess
from pathlib import Path

import yaml

pytestmark = [pytest.mark.integration]


REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "bootstrap-config"


def test_bootstrap_config_creates_split_starter_layout(tmp_path) -> None:
    config_root = tmp_path / "secondbrain"
    result = subprocess.run(
        [
            "bash",
            str(SCRIPT_PATH),
            "--config-root",
            str(config_root),
            "--repo-root",
            str(REPO_ROOT),
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    root_payload = yaml.safe_load((config_root / "config.yaml").read_text(encoding="utf-8"))
    assert "imports" in root_payload
    assert (config_root / "config.d" / "10-paths.yaml").exists()
    assert (config_root / "config.d" / "15-time.yaml").exists()
    assert (config_root / "config.d" / "40-apple-core.yaml").exists()
    assert (config_root / "config.d" / "41-apple-mail.yaml").exists()
    assert (config_root / "config.d" / "42-apple-calendar.yaml").exists()
    assert (config_root / "config.d" / "43-integrations.yaml").exists()
    assert (config_root / "config.d" / "90-machine.yaml").exists()
    assert (config_root / "config.d" / "99-secrets.yaml").exists()
    paths_payload = yaml.safe_load(
        (config_root / "config.d" / "10-paths.yaml").read_text(encoding="utf-8")
    )
    assert paths_payload["paths"]["state_dir"] == str(
        (Path.home() / ".secondbrain" / "state").resolve()
    )
    repo_state = (Path(__file__).resolve().parents[2] / "brain" / "state").resolve()
    assert paths_payload["paths"]["state_dir"] != str(repo_state)


def test_bootstrap_config_splits_seed_config(tmp_path) -> None:
    config_root = tmp_path / "secondbrain"
    seed_path = tmp_path / "seed.yaml"
    seed_path.write_text(
        yaml.safe_dump(
            {
                "apple": {
                    "enabled": True,
                    "preferred_provider": "native",
                    "preferred_mail_account_names": ["Exchange"],
                    "preferred_calendar_names": ["Work"],
                    "local_index_enabled": True,
                },
                "calendar": {
                    "enable_local_ics": True,
                },
                "integrations": {
                    "obsidian_enabled": True,
                },
                "chat": {
                    "default_provider": "gemini",
                },
                "time": {
                    "timezone": "Asia/Kolkata",
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            "bash",
            str(SCRIPT_PATH),
            "--config-root",
            str(config_root),
            "--repo-root",
            str(REPO_ROOT),
            "--seed-config",
            str(seed_path),
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    apple_core_payload = yaml.safe_load(
        (config_root / "config.d" / "40-apple-core.yaml").read_text(encoding="utf-8")
    )
    apple_mail_payload = yaml.safe_load(
        (config_root / "config.d" / "41-apple-mail.yaml").read_text(encoding="utf-8")
    )
    apple_calendar_payload = yaml.safe_load(
        (config_root / "config.d" / "42-apple-calendar.yaml").read_text(encoding="utf-8")
    )
    integrations_payload = yaml.safe_load(
        (config_root / "config.d" / "43-integrations.yaml").read_text(encoding="utf-8")
    )
    model_payload = yaml.safe_load(
        (config_root / "config.d" / "20-models.yaml").read_text(encoding="utf-8")
    )
    time_payload = yaml.safe_load(
        (config_root / "config.d" / "15-time.yaml").read_text(encoding="utf-8")
    )
    assert apple_core_payload["apple"]["enabled"] is True
    assert apple_core_payload["apple"]["preferred_provider"] == "native"
    assert apple_mail_payload["apple"]["preferred_mail_account_names"] == ["Exchange"]
    assert apple_mail_payload["apple"]["local_index_enabled"] is True
    assert apple_calendar_payload["apple"]["preferred_calendar_names"] == ["Work"]
    assert apple_calendar_payload["calendar"]["enable_local_ics"] is True
    assert integrations_payload["integrations"]["obsidian_enabled"] is True
    assert time_payload["time"]["timezone"] == "Asia/Kolkata"
    assert model_payload["chat"]["default_provider"] == "gemini"


def test_bootstrap_config_supports_portable_path_overrides(tmp_path) -> None:
    config_root = tmp_path / "portable-config"
    state_dir = tmp_path / "portable-state"
    vault_dir = tmp_path / "portable-vault"
    prompts_dir = vault_dir / "_prompts"

    result = subprocess.run(
        [
            "bash",
            str(SCRIPT_PATH),
            "--config-root",
            str(config_root),
            "--repo-root",
            str(REPO_ROOT),
            "--state-dir",
            str(state_dir),
            "--vault-dir",
            str(vault_dir),
            "--prompts-dir",
            str(prompts_dir),
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    paths_payload = yaml.safe_load(
        (config_root / "config.d" / "10-paths.yaml").read_text(encoding="utf-8")
    )
    assert paths_payload["paths"]["state_dir"] == str(state_dir.resolve())
    assert paths_payload["paths"]["vault"] == str(vault_dir.resolve())
    assert paths_payload["paths"]["prompts_dir"] == str(prompts_dir.resolve())
