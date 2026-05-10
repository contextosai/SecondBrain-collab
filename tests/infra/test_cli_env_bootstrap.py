"""Tests for CLI environment bootstrap behavior."""

from __future__ import annotations

import os

import brain.cli as cli_module


def test_bootstrap_env_loads_keys_env_file(monkeypatch, tmp_path) -> None:
    key_name = "SB_TEST_BOOTSTRAP_ONLY"
    key_value = "loaded-from-keys-env"
    keys_file = tmp_path / "keys.env"
    keys_file.write_text(f"{key_name}={key_value}\n", encoding="utf-8")

    monkeypatch.delenv(key_name, raising=False)
    monkeypatch.setenv("SB_KEYS_ENV_FILE", str(keys_file))

    cli_module._bootstrap_env()

    assert os.environ.get(key_name) == key_value


def test_bootstrap_env_does_not_override_existing_env(monkeypatch, tmp_path) -> None:
    key_name = "SB_TEST_BOOTSTRAP_NO_OVERRIDE"
    keys_file = tmp_path / "keys.env"
    keys_file.write_text(f"{key_name}=from-file\n", encoding="utf-8")

    monkeypatch.setenv(key_name, "from-env")
    monkeypatch.setenv("SB_KEYS_ENV_FILE", str(keys_file))

    cli_module._bootstrap_env()

    assert os.environ.get(key_name) == "from-env"
