"""Provider capability and routing diagnostics."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any

from brain.obs import RuntimeObservationStore
from brain.providers.provider_registry import ProviderSpec, chat_provider_names, provider_specs
from brain.providers.setup_hints import provider_requirement_status, provider_setup_hint
from brain.runtime.contracts import ProviderCapability

CAPABILITY_KEYS: tuple[str, ...] = (
    "streaming",
    "server_cancel",
    "tool_calls",
    "parallel_tool_calls",
    "forced_tool_choice",
    "structured_output",
    "response_json_schema",
    "model_discovery",
    "usage_reporting",
    "cache_token_reporting",
    "prompt_caching",
    "reasoning_controls",
    "thinking_trace",
    "reasoning_token_reporting",
    "hosted_web_search",
    "hosted_code_execution",
    "file_search",
    "multimodal_input",
    "image_output",
    "audio_live",
    "context_window",
)

CapabilityState = str


def _capability_defaults() -> dict[str, CapabilityState]:
    return {key: "unknown" for key in CAPABILITY_KEYS}


def _configured_model(spec: ProviderSpec) -> str | None:
    if spec.model_env:
        configured = os.environ.get(spec.model_env, "").strip()
        if configured:
            return configured
    return spec.default_model


def _family_capabilities(spec: ProviderSpec, *, model: str | None) -> dict[str, CapabilityState]:
    caps = _capability_defaults()
    family = spec.family

    # Server-side cancellation is available for the Serve chat request lifecycle.
    # Provider-level socket cancellation remains best effort for most HTTP SDKs.
    caps["server_cancel"] = "partial"
    caps["model_discovery"] = "supported" if spec.supports_model_discovery else "unsupported"

    if family in {"openai", "azure_openai", "openai_compatible", "vertex_openai"}:
        # OpenAI / Azure-OpenAI: prompt_cache_key sent on every request for
        # deterministic cache routing → "supported". OpenAI-compatible
        # servers (Groq, Mistral, Fireworks, …) often advertise some form of
        # caching but SecondBrain doesn't send routing hints to them, so the
        # behaviour is best-effort.
        openai_native = family in {"openai", "azure_openai"}
        caps.update(
            {
                "streaming": "supported",
                "tool_calls": "supported",
                "parallel_tool_calls": "partial",
                "forced_tool_choice": "supported",
                "structured_output": "supported",
                "response_json_schema": "supported",
                "usage_reporting": "supported" if family == "openai" else "partial",
                "cache_token_reporting": "supported" if family == "openai" else "partial",
                "prompt_caching": "supported" if openai_native else "unknown",
                "reasoning_controls": "supported" if family == "openai" else "unknown",
                "reasoning_token_reporting": "partial" if family == "openai" else "unknown",
                "thinking_trace": "unsupported",
                "context_window": "unknown",
            }
        )
    elif family == "anthropic":
        caps.update(
            {
                "streaming": "supported",
                "tool_calls": "supported",
                "parallel_tool_calls": "partial",
                "forced_tool_choice": "partial",
                "structured_output": "supported",
                "response_json_schema": "partial",
                "usage_reporting": "supported",
                "cache_token_reporting": "supported",
                "prompt_caching": "supported",
                "reasoning_controls": "supported",
                "thinking_trace": "supported",
                "reasoning_token_reporting": "partial",
                "multimodal_input": "supported",
                "context_window": "supported",
            }
        )
    elif family == "gemini":
        caps.update(
            {
                "streaming": "supported",
                "tool_calls": "supported",
                "parallel_tool_calls": "supported",
                "forced_tool_choice": "supported",
                "structured_output": "supported",
                "response_json_schema": "supported",
                "usage_reporting": "supported",
                "cache_token_reporting": "supported",
                # Gemini caching requires creating ``cachedContent`` resources
                # via a separate API and passing the ID on requests; this
                # provider only reports cachedContentTokenCount when an
                # externally-provisioned cache is hit. → partial.
                "prompt_caching": "partial",
                "reasoning_controls": "supported",
                "thinking_trace": "unsupported",
                "reasoning_token_reporting": "supported",
                "multimodal_input": "supported",
                "image_output": "partial" if model and "image" in model.lower() else "unsupported",
                "audio_live": "partial" if model and "audio" in model.lower() else "unsupported",
                "context_window": "supported",
            }
        )
    elif family == "bedrock":
        caps.update(
            {
                "streaming": "partial",
                "tool_calls": "supported",
                "parallel_tool_calls": "partial",
                "forced_tool_choice": "partial",
                "structured_output": "partial",
                "response_json_schema": "partial",
                "usage_reporting": "supported",
                "cache_token_reporting": "supported",
                # Bedrock Converse requires explicit ``cachePoint`` blocks on
                # the request to write to cache. The current adapter only
                # surfaces cacheReadInputTokens on the response, so cache
                # writes are not driven from SecondBrain. → partial.
                "prompt_caching": "partial",
                "reasoning_controls": "partial",
                "thinking_trace": "partial",
                "context_window": "unknown",
            }
        )
    elif family == "cohere":
        caps.update(
            {
                "streaming": "supported",
                "tool_calls": "supported",
                "parallel_tool_calls": "partial",
                "forced_tool_choice": "unknown",
                "structured_output": "supported",
                "response_json_schema": "supported",
                "usage_reporting": "supported",
                "cache_token_reporting": "unsupported",
                "prompt_caching": "unknown",
                "reasoning_controls": "partial",
                "thinking_trace": "unsupported",
                "context_window": "unknown",
            }
        )
    elif family == "ollama":
        caps.update(
            {
                "streaming": "supported",
                "tool_calls": "partial",
                "structured_output": "partial",
                "usage_reporting": "partial",
                "cache_token_reporting": "unsupported",
                "prompt_caching": "unsupported",
                "reasoning_controls": "unknown",
                "thinking_trace": "unknown",
                "context_window": "unknown",
            }
        )
    elif family in {"local", "huggingface"}:
        caps.update(
            {
                "streaming": "partial",
                "tool_calls": "unsupported",
                "structured_output": "unsupported",
                "usage_reporting": "unsupported",
                "cache_token_reporting": "unsupported",
                "prompt_caching": "unsupported",
                "reasoning_controls": "unsupported",
                "thinking_trace": "unsupported",
                "context_window": "unknown",
            }
        )
    else:
        caps["streaming"] = "partial"

    # Hosted provider tools are not yet wired through SecondBrain's provider adapters.
    for key in ("hosted_web_search", "hosted_code_execution", "file_search"):
        if caps[key] == "unknown":
            caps[key] = "unsupported"
    return caps


def _limits_for_model(spec: ProviderSpec, model: str | None) -> dict[str, Any]:
    model_id = (model or "").lower()
    if "gpt-5.5" in model_id:
        return {"input_tokens": 1050000}
    if (
        "claude-opus-4-8" in model_id
        or "claude-opus-4-7" in model_id
        or "claude-sonnet-4-6" in model_id
    ):
        return {"input_tokens": 1000000}
    if "gpt-oss-120b" in model_id:
        return {"input_tokens": 131072}
    if "mistral-medium-3-5" in model_id:
        return {"input_tokens": 262144}
    if "command-a-03-2025" in model_id:
        return {"input_tokens": 256000}
    if "grok-4.3" in model_id:
        return {"input_tokens": 1000000}
    if "sonar-pro" in model_id:
        return {"input_tokens": 200000}
    if "qwen3-coder-plus" in model_id or "qwen3-coder-flash" in model_id:
        return {"input_tokens": 1000000, "output_tokens": 65536}
    if "qwen3-coder" in model_id:
        return {"input_tokens": 262144, "output_tokens": 65536}
    if "gemini-flash-latest" in model_id:
        return {"input_tokens": 1048576, "output_tokens": 65536}
    if "gemini-3.1" in model_id:
        return {"input_tokens": 1048576, "output_tokens": 65536}
    if spec.family == "gemini":
        if "image" in model_id:
            return {"input_tokens": 65536, "output_tokens": 32768}
        if "audio" in model_id or "live" in model_id:
            return {"input_tokens": 131072, "output_tokens": 8192}
        if "2.0-flash" in model_id and "lite" not in model_id:
            return {"input_tokens": 1048576, "output_tokens": 8192}
        if "2.0-flash-lite" in model_id:
            return {"input_tokens": 1048576, "output_tokens": 8192}
        if "2.5" in model_id or "3-" in model_id or "3.1" in model_id:
            return {"input_tokens": 1048576, "output_tokens": 65536}
    if spec.family == "anthropic":
        return {"input_tokens": 200000}
    return {}


def _limitations_for(spec: ProviderSpec, capabilities: dict[str, CapabilityState]) -> list[str]:
    family = spec.family
    limitations: list[str] = []
    if family == "openai":
        limitations.append(
            "Raw hidden reasoning is not exposed; only usage and supported summaries can be shown."
        )
        limitations.append("Hosted tools are not wired through the current Serve chat adapter.")
    elif family == "anthropic":
        limitations.append("Claude thinking text is provider-returned thinking or summary only.")
        limitations.append("Forced tool choice can be incompatible with extended thinking.")
    elif family == "gemini":
        limitations.append(
            "Gemini thought signatures preserve context but are not readable thinking traces."
        )
        limitations.append(
            "Thinking controls differ between Gemini 2.5 budgets and Gemini 3 levels."
        )
    elif family == "bedrock":
        limitations.append("Capabilities vary by underlying Bedrock model and region.")
    elif family == "cohere":
        limitations.append("Strict tool schemas depend on Chat API v2 model support.")
    elif family in {"local", "huggingface"}:
        limitations.append("Usage, cost, cache, and reasoning telemetry may be unavailable.")
    elif family == "ollama":
        limitations.append(
            "Tool and structured-output support depends on the local model and Ollama version."
        )
    if capabilities.get("streaming") == "partial":
        limitations.append(
            "Serve can stream lifecycle events, but provider tokens may arrive only after the call returns."  # noqa: E501
        )
    return limitations


def build_provider_capability(name: str) -> dict[str, Any] | None:
    spec = provider_specs().get(str(name or "").strip().lower())
    if spec is None:
        return None
    ready, detail = provider_requirement_status(name)
    model = _configured_model(spec)
    capabilities = _family_capabilities(spec, model=model)
    limits = _limits_for_model(spec, model)
    if limits.get("input_tokens") and capabilities.get("context_window") == "unknown":
        capabilities["context_window"] = "supported"
    embedding_names = {"openai", "cohere", "ollama", "huggingface", "hf", "local"}
    return ProviderCapability(
        name=name,
        provider=name,
        family=spec.family,
        default_model=model,
        configured=ready,
        streaming=capabilities["streaming"] in {"supported", "partial"},
        tool_calls=capabilities["tool_calls"] in {"supported", "partial"},
        structured_output=capabilities["structured_output"] in {"supported", "partial"},
        model_discovery=spec.supports_model_discovery,
        embeddings=name in embedding_names or spec.family in embedding_names,
        local_offline=spec.family in {"local", "ollama", "huggingface"},
        api_key_required=bool(spec.api_key_env and not spec.api_key_optional),
        setup_requirements={
            "ready": ready,
            "detail": detail,
            "api_key_env": spec.api_key_env,
            "model_env": spec.model_env,
            "api_base_env": spec.api_base_env,
            "api_version_env": spec.api_version_env,
            "setup_hint": provider_setup_hint(name),
        },
        capabilities=capabilities,
        limits=limits,
        limitations=_limitations_for(spec, capabilities),
    ).to_dict()


def provider_matrix_payload(*, chat_only: bool = False) -> dict[str, Any]:
    providers = []
    names = chat_provider_names() if chat_only else sorted(provider_specs())
    for name in names:
        row = build_provider_capability(name)
        if row is not None:
            providers.append(row)
    return {"providers": providers}


def provider_routes_payload(
    observation_store: RuntimeObservationStore,
    *,
    since_hours: int = 24,
    limit: int = 50,
) -> dict[str, Any]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max(0, int(since_hours)))
    events = observation_store.list_events(limit=max(limit * 4, limit))
    routes: list[dict[str, Any]] = []
    for event in events:
        event_type = str(event.get("event_type") or "")
        if event_type not in {"turn.completed", "turn.failed", "turn.fallback"}:
            continue
        created_at = str(event.get("ts") or event.get("occurred_at") or "")
        try:
            parsed = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            if parsed.astimezone(timezone.utc) < cutoff:
                continue
        except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            pass
        payload: dict[str, Any] = {}
        metadata: dict[str, Any] = {}
        if isinstance(event.get("outputs_json"), str):
            try:
                loaded = json.loads(str(event.get("outputs_json") or "{}"))
                payload = loaded if isinstance(loaded, dict) else {}
            except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                payload = {}
        if isinstance(event.get("metadata_json"), str):
            try:
                loaded = json.loads(str(event.get("metadata_json") or "{}"))
                metadata = loaded if isinstance(loaded, dict) else {}
            except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                metadata = {}
        raw_metrics = metadata.get("metrics") if isinstance(metadata, dict) else {}
        metrics = raw_metrics if isinstance(raw_metrics, dict) else {}
        provider = str(metadata.get("provider") or payload.get("provider") or "")
        model = str(metadata.get("model") or payload.get("model") or "")
        failures = payload.get("provider_failures") if isinstance(payload, dict) else []
        failures = failures if isinstance(failures, list) else []
        routes.append(
            {
                "event_type": event_type,
                "session_id": event.get("session_id"),
                "turn_id": metadata.get("turn_id"),
                "trace_id": event.get("trace_id"),
                "requested_provider": payload.get("requested_provider") or provider,
                "requested_model": payload.get("requested_model") or model,
                "actual_provider": payload.get("responding_provider") or provider,
                "actual_model": payload.get("responding_model") or model,
                "fallback_count": len(failures) + (1 if event_type == "turn.fallback" else 0),
                "failures": failures,
                "cost_usd": float(metrics.get("cost_usd") or payload.get("cost_usd") or 0.0),
                "created_at": created_at,
            }
        )
    return {"since_hours": since_hours, "routes": routes[: max(1, int(limit))]}
