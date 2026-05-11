"""OpenAI endpoint configuration tests."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from brain.providers.model_catalog import list_provider_models
from brain.providers.openai_config import (
    create_openai_client,
    normalize_openai_api_base_url,
    resolve_openai_api_base_url,
    resolve_openai_api_region,
    resolve_openai_client_config,
    resolve_openai_max_retries,
)
from brain.providers.openai_responses import OpenAIResponsesProvider
from brain.providers.setup_hints import provider_requirement_status


def test_openai_base_defaults_to_global_api_root(monkeypatch):
    monkeypatch.delenv("SB_OPENAI_API_BASE", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("SB_OPENAI_API_REGION", raising=False)

    assert resolve_openai_api_region() == "global"
    assert resolve_openai_api_base_url() == "https://api.openai.com/v1"


def test_openai_base_uses_us_region(monkeypatch):
    monkeypatch.delenv("SB_OPENAI_API_BASE", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setenv("SB_OPENAI_API_REGION", "us")

    assert resolve_openai_api_region() == "us"
    assert resolve_openai_api_base_url() == "https://us.api.openai.com/v1"


def test_openai_explicit_base_wins_over_region(monkeypatch):
    monkeypatch.setenv("SB_OPENAI_API_REGION", "us")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://ignored.example/v1")
    monkeypatch.setenv("SB_OPENAI_API_BASE", "https://api.openai.com")

    assert resolve_openai_api_base_url() == "https://api.openai.com/v1"


def test_openai_client_config_includes_sdk_scoping_and_retries(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_ORG_ID", "org_test")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "proj_test")
    monkeypatch.setenv("SB_OPENAI_MAX_RETRIES", "4")
    monkeypatch.setenv("SB_OPENAI_API_BASE", "https://us.api.openai.com")

    config = resolve_openai_client_config()

    assert config.client_kwargs(timeout_s=12) == {
        "api_key": "sk-test",
        "base_url": "https://us.api.openai.com/v1",
        "organization": "org_test",
        "project": "proj_test",
        "max_retries": 4,
        "timeout": 12,
    }


def test_openai_max_retries_rejects_invalid_values(monkeypatch):
    monkeypatch.setenv("SB_OPENAI_MAX_RETRIES", "-1")

    try:
        resolve_openai_max_retries()
    except ValueError as exc:
        assert "SB_OPENAI_MAX_RETRIES" in str(exc)
    else:  # pragma: no cover - defensive
        raise AssertionError("expected invalid retry configuration to fail")


def test_openai_base_normalization_keeps_custom_paths():
    assert (
        normalize_openai_api_base_url("https://gateway.example/openai/v1/")
        == "https://gateway.example/openai/v1"
    )


def test_openai_requirement_status_rejects_unknown_region(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("SB_OPENAI_API_BASE", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setenv("SB_OPENAI_API_REGION", "moon")

    ready, detail = provider_requirement_status("openai")

    assert ready is False
    assert "SB_OPENAI_API_REGION" in detail
    assert "global" in detail
    assert "us" in detail


def test_openai_responses_provider_passes_region_base_url(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("SB_OPENAI_API_REGION", "us")
    monkeypatch.setenv("OPENAI_ORG_ID", "org_test")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "proj_test")
    monkeypatch.setenv("SB_OPENAI_MAX_RETRIES", "1")
    monkeypatch.delenv("SB_OPENAI_API_BASE", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)

    with patch("openai.OpenAI") as mock_openai:
        instance = MagicMock()
        instance.responses.create.return_value = MagicMock(output=[], usage=None)
        mock_openai.return_value = instance

        provider = OpenAIResponsesProvider()
        provider.generate(messages=[{"role": "user", "content": "hi"}], tools=[])

    _, kwargs = mock_openai.call_args
    assert kwargs["base_url"] == "https://us.api.openai.com/v1"
    assert kwargs["organization"] == "org_test"
    assert kwargs["project"] == "proj_test"
    assert kwargs["max_retries"] == 1
    _, create_kwargs = instance.responses.create.call_args
    assert "tools" not in create_kwargs
    assert "tool_choice" not in create_kwargs


def test_openai_model_catalog_passes_explicit_base_url(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("SB_OPENAI_API_BASE", "https://us.api.openai.com")

    with patch("openai.OpenAI") as mock_openai:
        instance = MagicMock()
        instance.models.list.return_value = MagicMock(data=[])
        mock_openai.return_value = instance

        catalog = list_provider_models("openai")

    assert catalog.error is None
    _, kwargs = mock_openai.call_args
    assert kwargs["base_url"] == "https://us.api.openai.com/v1"


def test_openai_model_catalog_includes_configured_gated_model(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("SB_OPENAI_MODEL", "gpt-5.4-cyber")

    with patch("openai.OpenAI") as mock_openai:
        instance = MagicMock()
        instance.models.list.return_value = MagicMock(
            data=[
                {"id": "gpt-5.4"},
                {"id": "text-embedding-3-large"},
            ]
        )
        mock_openai.return_value = instance

        catalog = list_provider_models("openai")

    assert catalog.source == "api+env"
    assert "gpt-5.4" in catalog.models
    assert "gpt-5.4-cyber" in catalog.models
    assert "text-embedding-3-large" not in catalog.models


def test_create_openai_client_uses_resolved_config():
    config = resolve_openai_client_config(
        {
            "OPENAI_API_KEY": "sk-test",
            "SB_OPENAI_API_BASE": "https://api.openai.com",
            "OPENAI_ORG_ID": "org_test",
            "OPENAI_PROJECT_ID": "proj_test",
            "SB_OPENAI_MAX_RETRIES": "3",
        }
    )

    with patch("openai.OpenAI") as mock_openai:
        create_openai_client(config=config, timeout_s=5)

    _, kwargs = mock_openai.call_args
    assert kwargs == {
        "api_key": "sk-test",
        "base_url": "https://api.openai.com/v1",
        "organization": "org_test",
        "project": "proj_test",
        "max_retries": 3,
        "timeout": 5,
    }
