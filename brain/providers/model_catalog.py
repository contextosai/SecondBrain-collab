"""Provider model catalog discovery helpers."""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from .openai_config import create_openai_client, resolve_openai_client_config
from .provider_registry import (
    DEFAULT_ANTHROPIC_MODEL,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_OPENAI_MODEL,
    DEFAULT_QWEN_MODEL,
    DEFAULT_XAI_MODEL,
    ProviderSpec,
    get_provider_spec,
)

_OLLAMA_DEFAULT_HOST = "http://localhost:11434"

# ---------------------------------------------------------------------------
# Model alias resolution
# ---------------------------------------------------------------------------

#: Short aliases → canonical full model IDs.
MODEL_ALIASES: dict[str, str] = {
    # Anthropic
    "opus": DEFAULT_ANTHROPIC_MODEL,
    "sonnet": "claude-sonnet-4-6",
    "haiku": "claude-haiku-4-5-20251001",
    # OpenAI
    "gpt4": "gpt-4o",
    "gpt4o": "gpt-4o",
    "mini": "gpt-4o-mini",
    "o1": "o1",
    "o3": "o3",
    "o3mini": "o3-mini",
    "o4mini": "o4-mini",
    "gpt5": "gpt-5",
    "gpt55": DEFAULT_OPENAI_MODEL,
    "gpt5mini": "gpt-5-mini",
    "gpt5nano": "gpt-5-nano",
    # Gemini
    "gemini": DEFAULT_GEMINI_MODEL,
    "gemini-best": DEFAULT_GEMINI_MODEL,
    "flash": "gemini-3-flash-preview",
    "flash-lite": "gemini-2.5-flash-lite",
    "pro": DEFAULT_GEMINI_MODEL,
    "gemini-flash": "gemini-3-flash-preview",
    "gemini-pro": DEFAULT_GEMINI_MODEL,
    # xAI
    "grok": DEFAULT_XAI_MODEL,
    # Qwen Coder
    "qwen-coder": DEFAULT_QWEN_MODEL,
    "qwen-coder-latest": DEFAULT_QWEN_MODEL,
    "qwen3-coder": DEFAULT_QWEN_MODEL,
    "qwen3-coder-plus": DEFAULT_QWEN_MODEL,
    "qwen-coder-next": "qwen3-coder-next",
    # Local
    "local": "local-echo",
}


def resolve_model(alias_or_id: str) -> str:
    """Resolve a short alias or full model ID to the canonical model ID.

    Returns the input unchanged if it is not a known alias.

    Example::

        resolve_model("opus")  # -> "claude-opus-4-7"
        resolve_model("claude-sonnet-4-6")  # -> "claude-sonnet-4-6" (unchanged)
    """
    return MODEL_ALIASES.get(alias_or_id.lower().strip(), alias_or_id)


@dataclass
class ModelCatalog:
    """Resolved model catalog for one provider."""

    provider: str
    models: list[str] = field(default_factory=list)
    source: str = "unknown"
    error: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "provider": self.provider,
            "source": self.source,
            "count": len(self.models),
            "models": list(self.models),
            "error": self.error,
        }


_OPENAI_EXCLUDED_PREFIXES = (
    "text-embedding",
    "whisper",
    "tts-",
    "dall-e",
    "gpt-image",
    "omni-moderation",
    "moderation",
)

_OPENAI_COMPATIBLE_EXCLUDED_SUBSTRINGS = (
    "embedding",
    "image",
    "video",
    "audio",
    "speech",
    "transcribe",
    "transcription",
    "moderation",
)

_PROVIDER_SPECIFIC_EXCLUDED_SUBSTRINGS: dict[str, tuple[str, ...]] = {
    "xai": ("multi-agent",),
}


def _sort_unique(models: list[str]) -> list[str]:
    return sorted(set(m for m in models if m))


def _is_chat_like_openai_model(model_id: str) -> bool:
    value = model_id.strip().lower()
    if not value:
        return False
    if value.startswith(_OPENAI_EXCLUDED_PREFIXES):
        return False
    if value.startswith(("gpt", "o", "chatgpt")):
        return True
    # Keep unknowns hidden by default for cleaner UX.
    return False


def _is_chat_like_openai_compatible_model(provider: str, model_id: str) -> bool:
    value = model_id.strip().lower()
    if not value:
        return False
    if value.startswith(_OPENAI_EXCLUDED_PREFIXES):
        return False
    if any(part in value for part in _OPENAI_COMPATIBLE_EXCLUDED_SUBSTRINGS):
        return False
    if any(part in value for part in _PROVIDER_SPECIFIC_EXCLUDED_SUBSTRINGS.get(provider, ())):
        return False
    return True


def list_openai_models(*, include_non_chat: bool = False, timeout_s: int = 10) -> ModelCatalog:
    """List OpenAI models using the official models API."""
    try:
        config = resolve_openai_client_config()
    except ValueError as exc:
        return ModelCatalog(provider="openai", source="api", error=str(exc))
    if not config.api_key:
        return ModelCatalog(
            provider="openai",
            source="api",
            error="OPENAI_API_KEY is not set",
        )

    try:
        client = create_openai_client(config=config, timeout_s=timeout_s)
        page = client.models.list()
        rows = list(getattr(page, "data", []) or [])
        model_ids: list[str] = []
        for row in rows:
            model_id = getattr(row, "id", None)
            if model_id is None and isinstance(row, dict):
                model_id = row.get("id")
            if not model_id:
                continue
            model_id = str(model_id)
            if include_non_chat or _is_chat_like_openai_model(model_id):
                model_ids.append(model_id)
        return ModelCatalog(provider="openai", models=_sort_unique(model_ids), source="api")
    except Exception as exc:
        return ModelCatalog(provider="openai", source="api", error=str(exc))


def list_gemini_models(*, include_non_chat: bool = False, timeout_s: int = 10) -> ModelCatalog:
    """List Gemini models via Google Generative Language REST API."""
    api_key = os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        return ModelCatalog(
            provider="gemini",
            source="api",
            error="GOOGLE_API_KEY is not set",
        )

    base_url = "https://generativelanguage.googleapis.com/v1beta/models"
    model_names: list[str] = []
    page_token = ""
    try:
        for _ in range(5):
            params = {"key": api_key, "pageSize": 200}
            if page_token:
                params["pageToken"] = page_token
            url = f"{base_url}?{urllib.parse.urlencode(params)}"
            with urllib.request.urlopen(url, timeout=timeout_s) as resp:
                payload = json.loads(resp.read().decode("utf-8"))

            for row in payload.get("models", []) or []:
                name = str(row.get("name", "")).strip()
                if not name:
                    continue
                short = name.split("/", 1)[-1]
                methods = row.get("supportedGenerationMethods") or []
                supports_chat = "generateContent" in methods or "streamGenerateContent" in methods
                if include_non_chat or supports_chat:
                    model_names.append(short)

            page_token = str(payload.get("nextPageToken", "")).strip()
            if not page_token:
                break
        return ModelCatalog(provider="gemini", models=_sort_unique(model_names), source="api")
    except Exception as exc:
        return ModelCatalog(provider="gemini", source="api", error=str(exc))


def list_anthropic_models(*, timeout_s: int = 10) -> ModelCatalog:
    """List Anthropic models via /v1/models."""
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        return ModelCatalog(
            provider="anthropic",
            source="api",
            error="ANTHROPIC_API_KEY is not set",
        )

    req = urllib.request.Request(
        "https://api.anthropic.com/v1/models",
        headers={
            "x-api-key": api_key,
            "anthropic-version": os.environ.get("ANTHROPIC_API_VERSION", "2023-06-01"),
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        model_ids = [str(item.get("id", "")).strip() for item in payload.get("data", []) or []]
        return ModelCatalog(provider="anthropic", models=_sort_unique(model_ids), source="api")
    except Exception as exc:
        return ModelCatalog(provider="anthropic", source="api", error=str(exc))


def list_cohere_models(
    provider: str,
    spec: ProviderSpec,
    *,
    current_model: str | None = None,
    timeout_s: int = 10,
) -> ModelCatalog:
    api_key = os.environ.get(spec.api_key_env, "").strip() if spec.api_key_env else ""
    if not api_key:
        return _fallback_catalog(
            provider,
            spec,
            current_model=current_model,
            error=f"{spec.api_key_env} is not set",
        )
    api_base = (os.environ.get(spec.api_base_env, "").strip() if spec.api_base_env else "") or (
        spec.default_api_base or ""
    )
    if not api_base:
        return _fallback_catalog(
            provider,
            spec,
            current_model=current_model,
            error=f"{spec.api_base_env} is not set" if spec.api_base_env else "API base is not set",
        )
    req = urllib.request.Request(
        url=f"{api_base.rstrip('/')}/v1/models",
        headers={"Authorization": f"Bearer {api_key}"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return ModelCatalog(provider=provider, models=_extract_model_ids(payload), source="api")
    except Exception as exc:  # pragma: no cover - env dependent
        return _fallback_catalog(provider, spec, current_model=current_model, error=str(exc))


def list_ollama_models(*, timeout_s: int = 10) -> ModelCatalog:
    """List models available in the local Ollama daemon via /api/tags."""
    host = os.environ.get("SB_OLLAMA_HOST", _OLLAMA_DEFAULT_HOST).rstrip("/")
    try:
        from ollama import Client  # type: ignore[import]

        client = Client(host=host)
        response = client.list()
        model_names = [str(m.model) for m in (response.models or []) if getattr(m, "model", None)]
        return ModelCatalog(provider="ollama", models=_sort_unique(model_names), source="runtime")
    except ImportError:
        return ModelCatalog(
            provider="ollama",
            source="runtime",
            error="ollama package not installed. Run: .venv/bin/pip install ollama",
        )
    except Exception as exc:
        return ModelCatalog(provider="ollama", source="runtime", error=str(exc))


def _configured_model(spec: ProviderSpec, current_model: str | None) -> str:
    if current_model:
        return current_model.strip()
    if spec.model_env:
        value = os.environ.get(spec.model_env, "").strip()
        if value:
            return value
    return (spec.default_model or "").strip()


def _explicit_model(spec: ProviderSpec | None, current_model: str | None) -> str:
    if current_model:
        return current_model.strip()
    if spec and spec.model_env:
        return os.environ.get(spec.model_env, "").strip()
    return ""


def _fallback_catalog(
    provider: str,
    spec: ProviderSpec,
    *,
    current_model: str | None,
    error: str | None = None,
) -> ModelCatalog:
    model = _configured_model(spec, current_model)
    source = "env" if spec.model_env else "runtime"
    return ModelCatalog(
        provider=provider,
        models=[model] if model else [],
        source=source,
        error=error,
    )


def _extract_model_ids(payload: dict[str, Any]) -> list[str]:
    rows = payload.get("data") or payload.get("models") or []
    model_ids: list[str] = []
    for row in rows:
        if isinstance(row, dict):
            model_id = row.get("id") or row.get("name")
        else:
            model_id = getattr(row, "id", None) or getattr(row, "name", None)
        if model_id:
            model_ids.append(str(model_id).strip())
    return _sort_unique(model_ids)


def _join_openai_compatible_v1_url(api_base: str, path: str) -> str:
    base = api_base.rstrip("/")
    suffix = path.lstrip("/")
    if base.endswith("/v1"):
        return f"{base}/{suffix}"
    return f"{base}/v1/{suffix}"


def list_openai_compatible_models(
    provider: str,
    spec: ProviderSpec,
    *,
    current_model: str | None = None,
    include_non_chat: bool = False,
    timeout_s: int = 10,
) -> ModelCatalog:
    if not spec.supports_model_discovery:
        return _fallback_catalog(provider, spec, current_model=current_model)

    api_base = (os.environ.get(spec.api_base_env, "").strip() if spec.api_base_env else "") or (
        spec.default_api_base or ""
    )
    if not api_base:
        return _fallback_catalog(
            provider,
            spec,
            current_model=current_model,
            error=f"{spec.api_base_env} is not set" if spec.api_base_env else "API base is not set",
        )

    api_key = os.environ.get(spec.api_key_env, "").strip() if spec.api_key_env else ""
    if spec.api_key_env and not spec.api_key_optional and not api_key:
        return _fallback_catalog(
            provider,
            spec,
            current_model=current_model,
            error=f"{spec.api_key_env} is not set",
        )

    url = _join_openai_compatible_v1_url(api_base, "models")
    headers: dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url=url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        model_ids = _extract_model_ids(payload)
        if not include_non_chat:
            model_ids = [
                model_id
                for model_id in model_ids
                if _is_chat_like_openai_compatible_model(provider, model_id)
            ]
        return ModelCatalog(provider=provider, models=model_ids, source="api")
    except Exception as exc:  # pragma: no cover - env dependent
        return _fallback_catalog(provider, spec, current_model=current_model, error=str(exc))


def list_azure_models(
    provider: str,
    spec: ProviderSpec,
    *,
    current_model: str | None = None,
    timeout_s: int = 10,
) -> ModelCatalog:
    api_base = (os.environ.get(spec.api_base_env, "").strip() if spec.api_base_env else "").rstrip(
        "/"
    )
    if not api_base:
        return _fallback_catalog(
            provider,
            spec,
            current_model=current_model,
            error=f"{spec.api_base_env} is not set",
        )
    api_version = (
        os.environ.get(spec.api_version_env, "").strip() if spec.api_version_env else ""
    ) or (spec.default_api_version or "")
    if not api_version:
        return _fallback_catalog(
            provider,
            spec,
            current_model=current_model,
            error="Azure API version is not configured",
        )
    api_key = os.environ.get(spec.api_key_env, "").strip() if spec.api_key_env else ""
    if not api_key:
        return _fallback_catalog(
            provider,
            spec,
            current_model=current_model,
            error=f"{spec.api_key_env} is not set",
        )
    url = f"{api_base}/openai/models?api-version={urllib.parse.quote(api_version, safe='')}"
    req = urllib.request.Request(url=url, headers={"api-key": api_key}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return ModelCatalog(provider=provider, models=_extract_model_ids(payload), source="api")
    except Exception as exc:  # pragma: no cover - env dependent
        return _fallback_catalog(provider, spec, current_model=current_model, error=str(exc))


def list_provider_models(
    provider: str,
    *,
    current_model: str | None = None,
    include_non_chat: bool = False,
    timeout_s: int = 10,
) -> ModelCatalog:
    """List models for a provider with local fallback behavior."""
    name = provider.strip().lower()
    spec = get_provider_spec(name)
    if name == "openai":
        catalog = list_openai_models(include_non_chat=include_non_chat, timeout_s=timeout_s)
    elif name == "gemini":
        catalog = list_gemini_models(include_non_chat=include_non_chat, timeout_s=timeout_s)
    elif name == "anthropic":
        catalog = list_anthropic_models(timeout_s=timeout_s)
    elif name == "local":
        local_model = (current_model or os.environ.get("SB_LOCAL_MODEL") or "local-echo").strip()
        catalog = ModelCatalog(provider="local", models=[local_model], source="runtime")
    elif name in ("huggingface", "hf"):
        from .huggingface import DEFAULT_HF_MODEL

        hf_model = (current_model or os.environ.get("SB_HF_MODEL") or DEFAULT_HF_MODEL).strip()
        catalog = ModelCatalog(provider="huggingface", models=[hf_model], source="env")
    elif name == "ollama":
        catalog = list_ollama_models(timeout_s=timeout_s)
    elif spec and spec.family == "bedrock":
        catalog = _fallback_catalog(name, spec, current_model=current_model)
    elif spec and spec.family == "cohere":
        catalog = list_cohere_models(
            name,
            spec,
            current_model=current_model,
            timeout_s=timeout_s,
        )
    elif spec and spec.family == "openai_compatible":
        catalog = list_openai_compatible_models(
            name,
            spec,
            current_model=current_model,
            include_non_chat=include_non_chat,
            timeout_s=timeout_s,
        )
    elif spec and spec.family == "replicate":
        catalog = _fallback_catalog(name, spec, current_model=current_model)
    elif spec and spec.family == "azure_openai":
        catalog = list_azure_models(
            name,
            spec,
            current_model=current_model,
            timeout_s=timeout_s,
        )
    elif spec and spec.family == "vertex_openai":
        catalog = _fallback_catalog(name, spec, current_model=current_model)
    else:
        catalog = ModelCatalog(provider=name, error=f"Unknown provider: {provider}")

    if spec is not None and not catalog.models:
        fallback_model = _configured_model(spec, current_model)
        if fallback_model:
            catalog.models = [fallback_model]
            catalog.source = (
                f"{catalog.source}+fallback"
                if catalog.source and catalog.source != "unknown"
                else "fallback"
            )
    if current_model and current_model not in catalog.models:
        catalog.models = _sort_unique([*catalog.models, current_model])
    explicit_model = _explicit_model(spec, current_model)
    if explicit_model and explicit_model not in catalog.models:
        catalog.models = _sort_unique([*catalog.models, explicit_model])
        if catalog.source == "api":
            catalog.source = "api+env"
    return catalog
