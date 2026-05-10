"""OpenAI API endpoint configuration helpers."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

OPENAI_API_KEY_ENV = "OPENAI_API_KEY"
OPENAI_API_BASE_ENV = "SB_OPENAI_API_BASE"
OPENAI_API_REGION_ENV = "SB_OPENAI_API_REGION"
OPENAI_BASE_URL_ENV = "OPENAI_BASE_URL"
OPENAI_ORG_ID_ENV = "OPENAI_ORG_ID"
OPENAI_PROJECT_ID_ENV = "OPENAI_PROJECT_ID"
OPENAI_MAX_RETRIES_ENV = "SB_OPENAI_MAX_RETRIES"

OPENAI_GLOBAL_API_BASE = "https://api.openai.com"
OPENAI_US_API_BASE = "https://us.api.openai.com"

OPENAI_REGION_BASES: dict[str, str] = {
    "global": OPENAI_GLOBAL_API_BASE,
    "us": OPENAI_US_API_BASE,
}

_OPENAI_REGION_ALIASES: dict[str, str] = {
    "": "global",
    "default": "global",
    "global": "global",
    "world": "global",
    "usa": "us",
    "united_states": "us",
    "united-states": "us",
    "unitedstates": "us",
    "us": "us",
}


@dataclass(frozen=True)
class OpenAIClientConfig:
    """Resolved configuration for the OpenAI Python SDK client."""

    api_key: str
    base_url: str
    organization: str | None = None
    project: str | None = None
    max_retries: int = 2

    def client_kwargs(self, *, timeout_s: float | int | None = None) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "api_key": self.api_key or None,
            "base_url": self.base_url,
            "max_retries": self.max_retries,
        }
        if self.organization:
            kwargs["organization"] = self.organization
        if self.project:
            kwargs["project"] = self.project
        if timeout_s is not None:
            kwargs["timeout"] = timeout_s
        return kwargs


def normalize_openai_api_base_url(raw_base_url: str) -> str:
    """Return a base URL suitable for the OpenAI Python SDK.

    Users commonly configure the official endpoint as just
    ``https://api.openai.com``. The SDK expects the versioned API root, so for
    bare origins we append ``/v1`` while leaving already-versioned or custom
    path-based bases untouched.
    """

    value = str(raw_base_url or "").strip().rstrip("/")
    if not value:
        raise ValueError("OpenAI API base URL is empty.")

    parsed = urlsplit(value)
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f"OpenAI API base URL must be an absolute URL: {raw_base_url!r}.")

    path = parsed.path.rstrip("/")
    if path in {"", "/"}:
        path = "/v1"
    return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment))


def resolve_openai_api_region(env: Mapping[str, str] | None = None) -> str:
    """Return the effective OpenAI API region selector."""

    values = os.environ if env is None else env
    raw_region = str(values.get(OPENAI_API_REGION_ENV, "global") or "global").strip().lower()
    normalized = raw_region.replace(" ", "_")
    region = _OPENAI_REGION_ALIASES.get(normalized)
    if region is None:
        supported = ", ".join(sorted(OPENAI_REGION_BASES))
        raise ValueError(
            f"Unsupported {OPENAI_API_REGION_ENV}={raw_region!r}. Expected one of: {supported}."
        )
    return region


def resolve_openai_api_base_url(env: Mapping[str, str] | None = None) -> str:
    """Resolve the OpenAI API base URL from explicit base or region config.

    Precedence:
    1. ``SB_OPENAI_API_BASE`` for SecondBrain-specific endpoint overrides.
    2. ``OPENAI_BASE_URL`` for compatibility with the OpenAI SDK ecosystem.
    3. ``SB_OPENAI_API_REGION`` with ``global`` as the default.
    """

    values = os.environ if env is None else env
    explicit_base = str(values.get(OPENAI_API_BASE_ENV, "") or "").strip()
    if explicit_base:
        return normalize_openai_api_base_url(explicit_base)

    sdk_base = str(values.get(OPENAI_BASE_URL_ENV, "") or "").strip()
    if sdk_base:
        return normalize_openai_api_base_url(sdk_base)

    region = resolve_openai_api_region(values)
    return normalize_openai_api_base_url(OPENAI_REGION_BASES[region])


def _optional_env(values: Mapping[str, str], name: str) -> str | None:
    value = str(values.get(name, "") or "").strip()
    return value or None


def resolve_openai_max_retries(env: Mapping[str, str] | None = None) -> int:
    """Return the configured OpenAI SDK retry count."""

    values = os.environ if env is None else env
    raw_value = str(values.get(OPENAI_MAX_RETRIES_ENV, "") or "").strip()
    if not raw_value:
        return 2
    try:
        value = int(raw_value)
    except ValueError as exc:
        raise ValueError(f"{OPENAI_MAX_RETRIES_ENV} must be an integer.") from exc
    if value < 0:
        raise ValueError(f"{OPENAI_MAX_RETRIES_ENV} must be greater than or equal to 0.")
    return value


def resolve_openai_client_config(
    env: Mapping[str, str] | None = None,
    *,
    api_key: str | None = None,
    base_url: str | None = None,
) -> OpenAIClientConfig:
    """Resolve the OpenAI SDK client configuration."""

    values = os.environ if env is None else env
    resolved_api_key = (
        str(api_key).strip()
        if api_key is not None
        else str(values.get(OPENAI_API_KEY_ENV, "") or "").strip()
    )
    resolved_base_url = (
        normalize_openai_api_base_url(base_url) if base_url else resolve_openai_api_base_url(values)
    )
    return OpenAIClientConfig(
        api_key=resolved_api_key,
        base_url=resolved_base_url,
        organization=_optional_env(values, OPENAI_ORG_ID_ENV),
        project=_optional_env(values, OPENAI_PROJECT_ID_ENV),
        max_retries=resolve_openai_max_retries(values),
    )


def create_openai_client(
    *,
    config: OpenAIClientConfig | None = None,
    timeout_s: float | int | None = None,
):
    """Create an OpenAI Python SDK client from resolved SecondBrain config."""

    try:
        from openai import OpenAI
    except ImportError as exc:
        raise RuntimeError("OpenAI SDK missing. Install with `pip install openai`.") from exc

    resolved = config or resolve_openai_client_config()
    return OpenAI(**resolved.client_kwargs(timeout_s=timeout_s))
