"""Per-runtime provider overrides — endpoint, headers, credentials, model.

The :mod:`brain.providers.provider_registry` module defines the *static*
shape of every supported provider (default API base, env var names, default
model). At runtime there are scenarios where a single agent run wants to
point a provider somewhere else without mutating environment variables:

* enterprise gateways / LiteLLM proxies in front of OpenAI, Anthropic, etc.
* compliance shims that inject tracing or attribution headers
* per-session test stubs that route to a captured-record server
* ad-hoc developer overrides that should not leak across processes

``ProviderOverride`` captures any subset of these knobs. ``ProviderOverrides``
is a small container keyed by provider name, plus a ``default`` override that
applies when no per-provider entry exists. ``resolve_provider_settings``
merges the registry spec with overrides and the process environment to
produce a fully resolved :class:`ResolvedProviderSettings` value, which is
what providers should actually consume when constructing clients.

Precedence (highest first):

1. ``ProviderOverride`` for that provider (per-field)
2. ``ProviderOverride`` listed under ``default``
3. environment variables defined by the spec
4. spec defaults

The merge is pure — no env mutation, no global state.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Mapping

from .provider_registry import ProviderSpec, get_provider_spec


__all__ = [
    "ProviderOverride",
    "ProviderOverrides",
    "ResolvedProviderSettings",
    "resolve_provider_settings",
]


_EMPTY_HEADERS: Mapping[str, str] = MappingProxyType({})


# ---------------------------------------------------------------------------
# ProviderOverride
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProviderOverride:
    """Subset of provider knobs to override for a runtime.

    Any field left as ``None`` (or empty for ``extra_headers``) falls through
    to the next layer. Headers always *merge* with the spec's defaults; pass
    ``replace_headers=True`` if you want to drop the spec headers entirely.
    """

    api_base: str | None = None
    api_key: str | None = None
    api_version: str | None = None
    model: str | None = None
    extra_headers: Mapping[str, str] = field(default_factory=lambda: dict(_EMPTY_HEADERS))
    replace_headers: bool = False

    def with_header(self, name: str, value: str) -> "ProviderOverride":
        """Return a new override with one extra header added."""
        merged = dict(self.extra_headers)
        merged[name] = value
        return replace(self, extra_headers=merged)


# ---------------------------------------------------------------------------
# ProviderOverrides
# ---------------------------------------------------------------------------


@dataclass
class ProviderOverrides:
    """Container of per-provider overrides plus an optional default.

    >>> overrides = ProviderOverrides()
    >>> overrides.set("openai", ProviderOverride(api_base="https://gateway.local"))
    >>> overrides.get("openai").api_base
    'https://gateway.local'
    """

    by_provider: dict[str, ProviderOverride] = field(default_factory=dict)
    default: ProviderOverride | None = None

    def set(self, provider: str, override: ProviderOverride) -> None:
        if not provider:
            raise ValueError("provider name must be non-empty")
        self.by_provider[provider.strip().lower()] = override

    def clear(self, provider: str) -> None:
        self.by_provider.pop(provider.strip().lower(), None)

    def get(self, provider: str) -> ProviderOverride | None:
        return self.by_provider.get(provider.strip().lower())

    def merged_for(self, provider: str) -> ProviderOverride:
        """Return a single override that combines the per-provider entry with default."""
        per = self.get(provider)
        if per is None and self.default is None:
            return ProviderOverride()
        if per is None:
            assert self.default is not None
            return self.default
        if self.default is None:
            return per
        return _layer(self.default, per)


def _layer(base: ProviderOverride, top: ProviderOverride) -> ProviderOverride:
    """Layer ``top`` over ``base``: top fields win, headers merge."""
    if top.replace_headers:
        merged_headers: Mapping[str, str] = dict(top.extra_headers)
    else:
        merged_headers = {**dict(base.extra_headers), **dict(top.extra_headers)}
    return ProviderOverride(
        api_base=top.api_base if top.api_base is not None else base.api_base,
        api_key=top.api_key if top.api_key is not None else base.api_key,
        api_version=top.api_version if top.api_version is not None else base.api_version,
        model=top.model if top.model is not None else base.model,
        extra_headers=merged_headers,
        replace_headers=top.replace_headers or base.replace_headers,
    )


# ---------------------------------------------------------------------------
# ResolvedProviderSettings
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ResolvedProviderSettings:
    """The final, ready-to-use provider configuration for a runtime."""

    provider: str
    family: str
    api_base: str | None
    api_key: str | None
    api_version: str | None
    model: str | None
    extra_headers: Mapping[str, str]

    @property
    def has_credential(self) -> bool:
        return bool(self.api_key)


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------


def _env_get(env: Mapping[str, str], name: str | None) -> str | None:
    if not name:
        return None
    value = env.get(name)
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def resolve_provider_settings(
    provider: str,
    *,
    overrides: ProviderOverrides | ProviderOverride | None = None,
    spec: ProviderSpec | None = None,
    env: Mapping[str, str] | None = None,
) -> ResolvedProviderSettings:
    """Merge spec defaults, environment, and overrides for *provider*.

    *spec* is looked up via the registry when not supplied. *env* defaults to
    ``os.environ``. *overrides* may be either a single ``ProviderOverride``
    (treated as the per-provider override) or a ``ProviderOverrides``
    container with optional default.
    """
    spec = spec or get_provider_spec(provider)
    if spec is None:
        raise ValueError(f"unknown provider: {provider!r}")
    env_map: Mapping[str, str] = env if env is not None else os.environ

    if isinstance(overrides, ProviderOverride):
        override = overrides
    elif isinstance(overrides, ProviderOverrides):
        override = overrides.merged_for(spec.name)
    else:
        override = ProviderOverride()

    api_base = (
        override.api_base
        or _env_get(env_map, spec.api_base_env)
        or spec.default_api_base
    )
    api_key = override.api_key or _env_get(env_map, spec.api_key_env)
    api_version = (
        override.api_version
        or _env_get(env_map, spec.api_version_env)
        or spec.default_api_version
    )
    model = override.model or _env_get(env_map, spec.model_env) or spec.default_model

    if override.replace_headers:
        headers: dict[str, str] = dict(override.extra_headers)
    else:
        headers = {**dict(spec.extra_headers), **dict(override.extra_headers)}

    return ResolvedProviderSettings(
        provider=spec.name,
        family=spec.family,
        api_base=api_base,
        api_key=api_key,
        api_version=api_version,
        model=model,
        extra_headers=MappingProxyType(headers),
    )
