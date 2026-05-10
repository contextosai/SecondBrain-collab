"""Tests for brain.providers.provider_overrides."""

from __future__ import annotations

import pytest

from brain.providers.provider_overrides import (
    ProviderOverride,
    ProviderOverrides,
    resolve_provider_settings,
)


# ---------------------------------------------------------------------------
# ProviderOverride
# ---------------------------------------------------------------------------


def test_override_with_header_returns_new_instance() -> None:
    base = ProviderOverride(api_base="https://gw.example/api")
    extended = base.with_header("X-Org", "acme")
    assert "X-Org" not in base.extra_headers
    assert extended.extra_headers["X-Org"] == "acme"
    assert extended.api_base == "https://gw.example/api"


# ---------------------------------------------------------------------------
# ProviderOverrides container
# ---------------------------------------------------------------------------


def test_set_and_get_override() -> None:
    overrides = ProviderOverrides()
    overrides.set("openai", ProviderOverride(api_base="https://proxy"))
    assert overrides.get("openai").api_base == "https://proxy"


def test_set_normalises_name_case() -> None:
    overrides = ProviderOverrides()
    overrides.set("OpenAI", ProviderOverride(api_base="https://proxy"))
    assert overrides.get("openai").api_base == "https://proxy"


def test_set_rejects_empty_name() -> None:
    overrides = ProviderOverrides()
    with pytest.raises(ValueError):
        overrides.set("", ProviderOverride())


def test_clear_removes_entry() -> None:
    overrides = ProviderOverrides()
    overrides.set("openai", ProviderOverride(api_key="x"))
    overrides.clear("openai")
    assert overrides.get("openai") is None


def test_merged_for_falls_through_to_default() -> None:
    overrides = ProviderOverrides(
        default=ProviderOverride(extra_headers={"X-Trace": "t1"}),
    )
    merged = overrides.merged_for("openai")
    assert merged.extra_headers == {"X-Trace": "t1"}


def test_merged_for_layers_default_then_provider() -> None:
    overrides = ProviderOverrides(
        default=ProviderOverride(extra_headers={"X-Trace": "t1", "X-Common": "c"}),
    )
    overrides.set(
        "openai",
        ProviderOverride(api_base="https://proxy", extra_headers={"X-Trace": "override"}),
    )
    merged = overrides.merged_for("openai")
    assert merged.api_base == "https://proxy"
    assert merged.extra_headers["X-Trace"] == "override"
    assert merged.extra_headers["X-Common"] == "c"


def test_merged_for_replace_headers_drops_default() -> None:
    overrides = ProviderOverrides(
        default=ProviderOverride(extra_headers={"X-Default": "yes"}),
    )
    overrides.set(
        "openai",
        ProviderOverride(extra_headers={"X-Only": "true"}, replace_headers=True),
    )
    merged = overrides.merged_for("openai")
    assert merged.extra_headers == {"X-Only": "true"}
    assert "X-Default" not in merged.extra_headers


# ---------------------------------------------------------------------------
# resolve_provider_settings
# ---------------------------------------------------------------------------


def test_resolve_with_no_overrides_uses_spec_defaults() -> None:
    resolved = resolve_provider_settings("openai", env={})
    assert resolved.provider == "openai"
    assert resolved.family == "openai"
    assert resolved.api_base == "https://api.openai.com"
    assert resolved.api_key is None
    assert resolved.has_credential is False


def test_resolve_uses_env_when_no_override() -> None:
    env = {
        "OPENAI_API_KEY": "sk-from-env",
        "SB_OPENAI_API_BASE": "https://env-base",
        "SB_OPENAI_MODEL": "env-model",
    }
    resolved = resolve_provider_settings("openai", env=env)
    assert resolved.api_key == "sk-from-env"
    assert resolved.api_base == "https://env-base"
    assert resolved.model == "env-model"


def test_resolve_override_wins_over_env() -> None:
    env = {
        "OPENAI_API_KEY": "sk-from-env",
        "SB_OPENAI_API_BASE": "https://env-base",
    }
    override = ProviderOverride(
        api_base="https://override-base",
        api_key="sk-from-override",
    )
    resolved = resolve_provider_settings("openai", overrides=override, env=env)
    assert resolved.api_base == "https://override-base"
    assert resolved.api_key == "sk-from-override"


def test_resolve_uses_overrides_container_for_provider() -> None:
    overrides = ProviderOverrides()
    overrides.set("anthropic", ProviderOverride(model="claude-haiku-4-5-20251001"))
    resolved = resolve_provider_settings("anthropic", overrides=overrides, env={})
    assert resolved.model == "claude-haiku-4-5-20251001"


def test_resolve_default_override_applies_to_all_providers() -> None:
    overrides = ProviderOverrides(
        default=ProviderOverride(extra_headers={"X-Trace-Id": "abc"}),
    )
    resolved = resolve_provider_settings("openai", overrides=overrides, env={})
    assert resolved.extra_headers["X-Trace-Id"] == "abc"


def test_resolve_unknown_provider_raises() -> None:
    with pytest.raises(ValueError):
        resolve_provider_settings("does-not-exist", env={})


def test_resolve_strips_blank_env_values() -> None:
    env = {"OPENAI_API_KEY": "   ", "SB_OPENAI_API_BASE": ""}
    resolved = resolve_provider_settings("openai", env=env)
    assert resolved.api_key is None
    # Empty env falls through to the spec default.
    assert resolved.api_base == "https://api.openai.com"


def test_resolve_headers_merge_spec_with_overrides() -> None:
    overrides = ProviderOverride(extra_headers={"X-Custom": "v"})
    resolved = resolve_provider_settings("openai", overrides=overrides, env={})
    assert resolved.extra_headers["X-Custom"] == "v"


def test_resolve_replace_headers_drops_spec_headers() -> None:
    # No spec currently sets extra_headers, but the wiring must respect the flag.
    overrides = ProviderOverride(
        extra_headers={"X-Only": "true"},
        replace_headers=True,
    )
    resolved = resolve_provider_settings("openai", overrides=overrides, env={})
    assert dict(resolved.extra_headers) == {"X-Only": "true"}


def test_resolve_returns_immutable_headers_view() -> None:
    resolved = resolve_provider_settings("openai", env={})
    with pytest.raises(TypeError):
        resolved.extra_headers["X"] = "y"  # type: ignore[index]


def test_resolve_for_self_model_provider_uses_env_and_default() -> None:
    env = {"SB_OLLAMA_HOST": "http://host:9999"}
    resolved = resolve_provider_settings("ollama", env=env)
    assert resolved.api_base == "http://host:9999"
    assert resolved.model == "qwen3.5:9b"


def test_resolve_azure_api_version_default_when_env_blank() -> None:
    resolved = resolve_provider_settings("azure", env={})
    assert resolved.api_version == "2024-10-21"


def test_resolve_azure_api_version_env_wins() -> None:
    resolved = resolve_provider_settings(
        "azure", env={"SB_AZURE_API_VERSION": "2025-01-01"}
    )
    assert resolved.api_version == "2025-01-01"


def test_resolve_azure_api_version_override_wins() -> None:
    overrides = ProviderOverride(api_version="2099-12-31")
    resolved = resolve_provider_settings("azure", overrides=overrides, env={})
    assert resolved.api_version == "2099-12-31"
