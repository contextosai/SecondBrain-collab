"""Shared provider setup hints usable outside the CLI package."""

from __future__ import annotations

import os

from .openai_config import resolve_openai_client_config
from .provider_registry import get_provider_spec, provider_specs

SYNTH_PROVIDER_ENV = {name: spec.api_key_env for name, spec in provider_specs().items()}

SYNTH_PROVIDER_SETUP_HINT = {
    name: (f"scripts/sb-secrets set {spec.api_key_env} ..." if spec.api_key_env else None)
    for name, spec in provider_specs().items()
}

_PROVIDER_PACKAGES: dict[str, tuple[str, str] | None] = {
    "openai": ("openai", ".venv/bin/pip install 'openai>=1.40.0'"),
    "huggingface": ("transformers", ".venv/bin/pip install transformers torch accelerate"),
    "hf": ("transformers", ".venv/bin/pip install transformers torch accelerate"),
    "ollama": ("ollama", ".venv/bin/pip install ollama"),
}


def provider_requirement_status(provider_name: str) -> tuple[bool, str]:
    normalized = str(provider_name or "").strip().lower()
    spec = get_provider_spec(normalized)
    if spec is None:
        return True, normalized
    if normalized == "openai":
        try:
            resolve_openai_client_config()
        except ValueError as exc:
            return False, str(exc)
    if normalized == "bedrock":
        access_key = os.environ.get("AWS_ACCESS_KEY_ID", "").strip()
        secret_key = os.environ.get("AWS_SECRET_ACCESS_KEY", "").strip()
        if access_key and secret_key:
            return True, normalized
        return (
            False,
            "bedrock selected but AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY are not set",
        )
    if normalized == "vertex":
        if (
            os.environ.get("SB_VERTEX_API_BASE")
            or os.environ.get("SB_VERTEX_PROJECT")
            or os.environ.get("GOOGLE_CLOUD_PROJECT")
            or os.environ.get("GCLOUD_PROJECT")
        ):
            return True, normalized
        return False, "vertex selected but SB_VERTEX_API_BASE or SB_VERTEX_PROJECT is not set"
    if spec.api_key_env is None or spec.api_key_optional:
        if spec.api_base_env and not (os.environ.get(spec.api_base_env) or spec.default_api_base):
            return False, f"{normalized} selected but {spec.api_base_env} is not set"
        return True, normalized
    if not os.environ.get(spec.api_key_env):
        return False, f"{normalized} selected but {spec.api_key_env} is not set"
    if spec.api_base_env and not (os.environ.get(spec.api_base_env) or spec.default_api_base):
        return False, f"{normalized} selected but {spec.api_base_env} is not set"
    return True, f"{normalized} via {spec.api_key_env}"


def provider_setup_hint(provider_name: str) -> str | None:
    normalized = str(provider_name or "").strip().lower()
    return SYNTH_PROVIDER_SETUP_HINT.get(normalized)


def provider_preflight_messages(provider_name: str) -> list[str]:
    """Return user-facing readiness messages for a provider, if any."""
    normalized = str(provider_name or "").strip().lower()

    pkg_info = _PROVIDER_PACKAGES.get(normalized)
    if pkg_info:
        pkg_module, install_cmd = pkg_info
        try:
            __import__(pkg_module)
        except ImportError:
            if normalized == "openai":
                return [
                    "OpenAI SDK missing.",
                    ".venv/bin/python -m ensurepip --upgrade",
                ]
            return [
                f"{pkg_module} package is required for the {normalized} provider.",
                install_cmd,
            ]

    provider_ready, provider_detail = provider_requirement_status(normalized)
    if provider_ready:
        return []

    hint = provider_setup_hint(normalized)
    messages = [f"{provider_detail}."]
    if hint:
        messages.append(f"Set it in `.env` or Keychain via `{hint}`.")
    else:
        messages.append("Configure the selected provider before starting chat.")
    return messages


def resolve_gemini_api_key() -> str:
    """Return the effective Gemini API key, preferring GOOGLE_API_KEY."""
    return os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY", "")


def gemini_missing_key_message(*, feature: str | None = None) -> str:
    """Return consistent Gemini setup guidance for user-facing errors."""
    base = "GOOGLE_API_KEY is not set."
    hint = provider_setup_hint("gemini")
    if feature and hint:
        return f"{base} Configure Gemini via `{hint}` to enable {feature}."
    if feature:
        return f"{base} Configure Gemini to enable {feature}."
    if hint:
        return f"{base} Configure Gemini via `{hint}`."
    return base
