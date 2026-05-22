from __future__ import annotations

import json

import pytest
import yaml
from typer.testing import CliRunner

from brain.cli import app
from brain.config import reset_settings

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_onboard_guided_setup_creates_config_and_summary(monkeypatch, temp_dir):
    config_path = temp_dir / "missing_config.yaml"
    vault_path = temp_dir / "vault"
    state_path = temp_dir / "state"

    monkeypatch.setenv("SB_CONFIG", str(config_path))
    monkeypatch.setenv("SB_VAULT_DIR", str(vault_path))
    monkeypatch.setenv("SB_STATE_DIR", str(state_path))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.setattr(
        "brain.cli.onboard.run_context_index",
        lambda json_out=False: {"status": "ok", "count": 7, "layers": {"USAGE": 2}},
    )
    monkeypatch.setattr(
        "brain.cli.onboard._run_onboard_knowledge_build",
        lambda vault_path: {"status": "ok", "files": 0, "chunks": 0, "routing": {}},
    )
    reset_settings()
    try:
        result = runner.invoke(
            app,
            ["onboard"],
            input="\nskip\nsafe\nn\nn\ny\n",
        )
    finally:
        reset_settings()

    assert result.exit_code == 0
    assert config_path.exists()
    assert vault_path.exists()
    assert (vault_path / "00_inbox").exists()
    assert (vault_path / "03_decisions").exists()
    assert (vault_path / "04_meetings").exists()
    assert "Environment Summary" in result.stdout
    assert "Promoted knowledge" in result.stdout
    assert "Offline context index" in result.stdout
    assert "sb home" in result.stdout
    assert "sb today" in result.stdout

    payload = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert payload["paths"]["vault"] == str(vault_path)
    assert payload["policies"]["permission_mode"] == "ask"
    assert payload["voice"]["enabled"] is False


def test_onboard_yes_json_persists_selected_defaults(test_env, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(
        "brain.cli.onboard._run_onboard_knowledge_build",
        lambda vault_path: {"status": "ok", "files": 3, "chunks": 9, "routing": {"promote": 2}},
    )
    monkeypatch.setattr(
        "brain.cli.onboard.run_context_index",
        lambda json_out=False: {"status": "ok", "count": 11, "layers": {"CODE": 11}},
    )
    reset_settings()
    try:
        result = runner.invoke(
            app,
            [
                "onboard",
                "--yes",
                "--provider",
                "openai",
                "--approval-mode",
                "full",
                "--enable-voice",
                "--build-knowledge",
                "--build-index",
                "--json",
            ],
        )
    finally:
        reset_settings()

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["provider"]["selected"] == "openai"
    assert payload["provider"]["status"] == "configured"
    assert payload["approval_mode"] == "full"
    assert payload["permission_mode"] == "auto_edit"
    assert payload["voice_enabled"] is True
    assert payload["promoted_knowledge"]["built_now"] is True
    assert payload["promoted_knowledge"]["detail"] == "3 files, 9 chunks"
    assert payload["context_index"]["built_now"] is True
    assert payload["context_index"]["detail"] == "11 items"
    assert payload["database"]["path"].endswith("runtime.db")
    assert payload["database"]["status"] in {"healthy", "partial"}
    assert set(payload["database"]["files"]) == {
        "runtime",
        "memory",
        "knowledge",
        "work",
        "travel",
        "antahkarana",
    }
    assert payload["database"]["files"]["runtime"]["path"].endswith("runtime.db")
    assert payload["next_commands"][0] == "sb home"
    assert "sb today" in payload["next_commands"]

    config_path = test_env["temp_dir"] / "test_config.yaml"
    config_data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert config_data["paths"]["vault"] == str(test_env["vault"])
    assert config_data["resilience"]["providers"] == ["openai"]
    assert config_data["policies"]["permission_mode"] == "auto_edit"
    assert config_data["voice"]["enabled"] is True


def test_onboard_json_uses_shared_provider_not_ready_status(test_env, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(
        "brain.cli.onboard._run_onboard_knowledge_build",
        lambda vault_path: {"status": "ok", "files": 0, "chunks": 0, "routing": {}},
    )
    reset_settings()
    try:
        result = runner.invoke(
            app,
            [
                "onboard",
                "--yes",
                "--provider",
                "openai",
                "--skip-knowledge",
                "--skip-index",
                "--json",
            ],
        )
    finally:
        reset_settings()

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["provider"]["selected"] == "openai"
    assert payload["provider"]["status"] == "not_ready"
    assert payload["provider"]["detail"] == "openai selected but OPENAI_API_KEY is not set"


def test_onboard_accepts_qwen_provider(test_env, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key")
    monkeypatch.setattr(
        "brain.cli.onboard._run_onboard_knowledge_build",
        lambda vault_path: {"status": "ok", "files": 0, "chunks": 0, "routing": {}},
    )
    reset_settings()
    try:
        result = runner.invoke(
            app,
            [
                "onboard",
                "--yes",
                "--provider",
                "qwen",
                "--skip-knowledge",
                "--skip-index",
                "--json",
            ],
        )
    finally:
        reset_settings()

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["provider"]["selected"] == "qwen"
    assert payload["provider"]["status"] == "configured"
    assert payload["provider"]["detail"] == "qwen via DASHSCOPE_API_KEY"

    config_path = test_env["temp_dir"] / "test_config.yaml"
    config_data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert config_data["resilience"]["providers"] == ["qwen"]


def test_onboard_preserves_existing_managed_config_without_force(test_env, monkeypatch):
    config_path = test_env["temp_dir"] / "test_config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "paths": {"vault": str(test_env["vault"])},
                "resilience": {"providers": ["anthropic"]},
                "policies": {"permission_mode": "plan"},
                "voice": {"enabled": False},
            }
        ),
        encoding="utf-8",
    )
    reset_settings()
    try:
        result = runner.invoke(
            app,
            [
                "onboard",
                "--yes",
                "--provider",
                "openai",
                "--approval-mode",
                "full",
                "--enable-voice",
                "--skip-knowledge",
                "--skip-index",
                "--json",
            ],
        )
    finally:
        reset_settings()

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["provider"]["selected"] == "anthropic"
    assert payload["approval_mode"] == "read_only"
    assert payload["permission_mode"] == "plan"
    assert payload["voice_enabled"] is False
    assert payload["config"]["changed_keys"] == []
    assert "resilience.providers" in payload["config"]["preserved_keys"]
    assert "policies.permission_mode" in payload["config"]["preserved_keys"]
    assert "voice.enabled" in payload["config"]["preserved_keys"]

    config_data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert config_data["resilience"]["providers"] == ["anthropic"]
    assert config_data["policies"]["permission_mode"] == "plan"
    assert config_data["voice"]["enabled"] is False


def test_onboard_force_overwrites_existing_managed_config(test_env, monkeypatch):
    config_path = test_env["temp_dir"] / "test_config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "paths": {"vault": str(test_env["vault"])},
                "resilience": {"providers": ["anthropic"]},
                "policies": {"permission_mode": "plan"},
                "voice": {"enabled": False},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    reset_settings()
    try:
        result = runner.invoke(
            app,
            [
                "onboard",
                "--yes",
                "--provider",
                "openai",
                "--approval-mode",
                "full",
                "--enable-voice",
                "--skip-knowledge",
                "--skip-index",
                "--force",
                "--json",
            ],
        )
    finally:
        reset_settings()

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert "resilience.providers" in payload["config"]["changed_keys"]
    assert "policies.permission_mode" in payload["config"]["changed_keys"]
    assert "voice.enabled" in payload["config"]["changed_keys"]
    assert payload["config"]["preserved_keys"] == []

    config_data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert config_data["resilience"]["providers"] == ["openai"]
    assert config_data["policies"]["permission_mode"] == "auto_edit"
    assert config_data["voice"]["enabled"] is True


def test_onboard_non_interactive_defaults_build_knowledge_before_optional_index(
    test_env, monkeypatch
):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    (test_env["vault"] / "note.md").write_text("# Note\nImportant repo workflow", encoding="utf-8")
    monkeypatch.setattr(
        "brain.cli.onboard._run_onboard_knowledge_build",
        lambda vault_path: {"status": "ok", "files": 1, "chunks": 2, "routing": {"promote": 1}},
    )
    monkeypatch.setattr(
        "brain.cli.onboard.run_context_index",
        lambda json_out=False: {"status": "ok", "count": 4, "layers": {"MEMORY": 4}},
    )
    reset_settings()
    try:
        result = runner.invoke(app, ["onboard", "--yes", "--json"])
    finally:
        reset_settings()

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["promoted_knowledge"]["built_now"] is True
    assert payload["context_index"]["built_now"] is True
