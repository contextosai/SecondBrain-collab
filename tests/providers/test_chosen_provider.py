"""The provider a user picks is the one that answers, plans and checks."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
import yaml

from brain.cli.onboard import OnboardChoices, _persist_choices
from brain.config import Settings
from brain.data_agent import DataAgent
from brain.providers.router import _DEFAULTS, ModelRouter, ModelTier
from brain.runtime.readiness import default_synthesis_provider_status


@pytest.fixture
def load(tmp_path, monkeypatch):
    """Load settings from a config with the given content."""
    monkeypatch.chdir(tmp_path)  # no project config
    monkeypatch.setenv("SB_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("SB_VAULT_DIR", str(tmp_path / "vault"))

    def _load(config: dict) -> Settings:
        path = tmp_path / "config.yaml"
        path.write_text(yaml.safe_dump(config), encoding="utf-8")
        return Settings.load(path)

    return _load


def _asked(settings: Settings, **agent_options) -> tuple[str, str | None]:
    """The provider and model `sb ask` turns to."""
    agent = DataAgent(settings=settings, event_log=MagicMock(), **agent_options)
    with patch("brain.providers.make_provider") as make:
        agent._get_provider()
    return make.call_args.args


def _planned(settings: Settings, tier: ModelTier = ModelTier.DEEP, **options):
    """The providers and model that planning and checking turn to."""
    with (
        patch("brain.providers.router.get_settings", return_value=settings),
        patch("brain.providers.router._load_toml_section", return_value=options.pop("toml", {})),
        patch("brain.providers.router.make_provider_chain") as chain,
    ):
        ModelRouter(**options).route(tier)
    return chain.call_args.args[0], chain.call_args.kwargs["model"]


def test_choice_saved_by_onboarding_is_used_everywhere(load, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key")
    settings = load({"resilience": {"providers": ["qwen"]}})

    assert settings.chat.default_provider == "qwen"  # sb chat
    assert _asked(settings) == ("qwen", None)
    assert _planned(settings) == (["qwen"], None)
    assert default_synthesis_provider_status(settings)[:2] == ("qwen", True)


def test_choice_made_for_chat_is_used_everywhere(load):
    settings = load({"chat": {"default_provider": "ollama", "default_model": "qwen3.5:4b"}})

    assert settings.resilience.providers == ["ollama"]
    assert _asked(settings) == ("ollama", "qwen3.5:4b")
    assert _planned(settings) == (["ollama"], "qwen3.5:4b")


def test_two_explicit_settings_are_both_respected(load):
    settings = load(
        {"chat": {"default_provider": "gemini"}, "resilience": {"providers": ["openai", "qwen"]}}
    )

    assert settings.chat.default_provider == "gemini"
    assert settings.resilience.providers == ["openai", "qwen"]


def test_without_a_choice_the_tier_defaults_apply(load):
    settings = load({})

    assert settings.chat.default_provider == "openai"
    assert _planned(settings) == (_DEFAULTS["deep"]["providers"], _DEFAULTS["deep"]["model"])


def test_a_local_choice_is_not_overruled_by_a_cloud_key(load, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    settings = load({"chat": {"default_provider": "ollama"}})

    for tier in (ModelTier.FAST, ModelTier.DEEP):
        assert _planned(settings, tier)[0] == ["ollama"]


def test_choosing_anthropic_keeps_a_model_per_tier(load):
    settings = load({"chat": {"default_provider": "anthropic"}})

    assert _planned(settings, ModelTier.FAST) == (["anthropic"], _DEFAULTS["fast"]["model"])
    assert _planned(settings, ModelTier.DEEP) == (["anthropic"], _DEFAULTS["deep"]["model"])


def test_router_config_still_wins(load):
    settings = load({"chat": {"default_provider": "ollama"}})
    toml = {"deep_providers": ["gemini"], "deep_model": "gemini-pro"}

    assert _planned(settings, toml=toml) == (["gemini"], "gemini-pro")


def test_model_named_on_the_command_line_plans_too(load):
    planned = _planned(load({}), override_provider="ollama", override_model="qwen3.5:4b")

    assert planned == (["ollama"], "qwen3.5:4b")


def test_naming_the_default_provider_keeps_its_model(load):
    """`--provider ollama` asked for Ollama's built-in model, which may not be installed."""
    settings = load({"chat": {"default_provider": "ollama", "default_model": "qwen3.5:4b"}})

    assert _asked(settings, provider_name="ollama") == ("ollama", "qwen3.5:4b")
    assert _planned(settings, override_provider="ollama") == (["ollama"], "qwen3.5:4b")
    assert _asked(settings, provider_name="ollama", model="other") == ("ollama", "other")


def test_another_provider_is_not_given_the_default_providers_model(load):
    settings = load({"chat": {"default_provider": "openai", "default_model": "gpt-test"}})

    assert _asked(settings, provider_name="ollama") == ("ollama", None)
    assert _planned(settings, override_provider="ollama") == (["ollama"], None)


def _onboard(tmp_path, existing: dict, provider: str, *, force: bool = False):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(existing), encoding="utf-8")
    choices = OnboardChoices(
        vault_path=tmp_path / "vault",
        provider=provider,
        approval_mode="safe",
        voice_enabled=False,
        build_knowledge=False,
        build_index=False,
    )
    result = _persist_choices(path, choices=choices, overwrite_existing=force)
    return result, Settings.load(path)


def test_onboarding_replaces_the_provider_make_setup_wrote(tmp_path, monkeypatch):
    """Setup writes Gemini and a Gemini model. Neither may outlive picking Qwen."""
    monkeypatch.chdir(tmp_path)
    setup = {"chat": {"default_provider": "gemini", "default_model": "gemini-3.1-pro-preview"}}

    result, settings = _onboard(tmp_path, setup, "qwen")

    assert (settings.chat.default_provider, settings.chat.default_model) == ("qwen", None)
    assert settings.resilience.providers == ["qwen"]
    assert {"chat.default_provider", "chat.default_model"} <= set(result.changed_keys)


def test_onboarding_without_force_keeps_an_earlier_choice(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    earlier = {"chat": {"default_provider": "gemini"}, "resilience": {"providers": ["gemini"]}}

    result, settings = _onboard(tmp_path, earlier, "qwen")

    assert settings.chat.default_provider == "gemini"
    assert "resilience.providers" in result.preserved_keys
    assert "chat.default_provider" not in result.changed_keys
