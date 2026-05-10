"""Tests for layered registry loading (repo + vault + DB snapshot)."""

from __future__ import annotations

from pathlib import Path

from brain.config import get_settings, reset_settings
from brain.state import RegistrySnapshotStore, run_migrations
from brain.tasks import list_task_templates


def test_agent_registry_merges_repo_and_vault(monkeypatch, test_env) -> None:
    repo_registry = Path(test_env["temp_dir"]) / "agent_profiles.repo.yaml"
    repo_registry.write_text(
        """
profiles:
  default:
    top_k: 9
  qa:
    description: QA reviewer
    think_level: medium
""".strip(),
        encoding="utf-8",
    )
    vault_dir = Path(test_env["vault"]) / "_registries"
    vault_dir.mkdir(parents=True, exist_ok=True)
    (vault_dir / "agent_profiles.yaml").write_text(
        """
profiles:
  default:
    top_k: 11
  qa:
    web_mode: off
    tool_sets: [testing, research]
""".strip(),
        encoding="utf-8",
    )

    monkeypatch.setenv("SB_AGENT_REGISTRY_PATH", str(repo_registry))
    reset_settings()
    settings = get_settings()

    assert settings.agents.profiles["default"].top_k == 11
    assert "qa" in settings.agents.profiles
    assert settings.agents.profiles["qa"].web_mode == "off"
    assert settings.agents.profiles["qa"].tool_sets == ["testing", "research"]


def test_agent_registry_snapshot_has_highest_precedence(test_env) -> None:
    reset_settings()
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    store = RegistrySnapshotStore(settings.paths.db_path)
    store.set(
        scope="agent_profiles",
        payload={
            "default_profile": "snapshot",
            "profiles": {
                "snapshot": {
                    "description": "Snapshot profile",
                    "think_level": "high",
                    "web_mode": "off",
                    "top_k": 4,
                    "max_steps": 5,
                    "timeout_s": 45,
                    "lane": "default",
                    "tool_sets": ["code", "testing"],
                }
            },
        },
        source="test",
    )

    reset_settings()
    loaded = get_settings()
    assert loaded.agents.default_profile == "snapshot"
    assert "snapshot" in loaded.agents.profiles
    assert loaded.agents.profiles["snapshot"].top_k == 4


def test_task_templates_can_be_overridden_by_repo_registry(monkeypatch, test_env) -> None:
    repo_registry = Path(test_env["temp_dir"]) / "task_templates.repo.yaml"
    repo_registry.write_text(
        """
templates:
  - template_id: tpl_custom_repo
    intent: custom
    description: Repo custom template
    required_approval_by_risk:
      high: [GATE_CUSTOM]
    proof_obligations: [PO_CUSTOM]
""".strip(),
        encoding="utf-8",
    )

    monkeypatch.setenv("SB_TASK_TEMPLATE_REGISTRY_PATH", str(repo_registry))
    reset_settings()
    templates = list_task_templates()
    by_id = {entry.template_id: entry for entry in templates}
    assert "tpl_custom_repo" in by_id
    assert by_id["tpl_custom_repo"].required_approval_by_risk.get("high") == ("GATE_CUSTOM",)


def test_task_templates_snapshot_overrides_repo_and_vault(monkeypatch, test_env) -> None:
    repo_registry = Path(test_env["temp_dir"]) / "task_templates.repo.yaml"
    repo_registry.write_text(
        """
templates:
  - template_id: tpl_repo_only
    intent: repo
    description: Repo template
""".strip(),
        encoding="utf-8",
    )
    vault_dir = Path(test_env["vault"]) / "_registries"
    vault_dir.mkdir(parents=True, exist_ok=True)
    (vault_dir / "task_templates.yaml").write_text(
        """
templates:
  - template_id: tpl_vault_only
    intent: vault
    description: Vault template
""".strip(),
        encoding="utf-8",
    )

    monkeypatch.setenv("SB_TASK_TEMPLATE_REGISTRY_PATH", str(repo_registry))
    reset_settings()
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    store = RegistrySnapshotStore(settings.paths.db_path)
    store.set(
        scope="task_templates",
        payload={
            "templates": [
                {
                    "template_id": "tpl_snapshot_only",
                    "intent": "snapshot",
                    "description": "Snapshot template",
                    "proof_obligations": ["PO_SNAPSHOT"],
                }
            ]
        },
        source="test",
    )

    reset_settings()
    templates = list_task_templates()
    assert len(templates) == 1
    assert templates[0].template_id == "tpl_snapshot_only"
