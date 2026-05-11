"""LLM provider selection."""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Iterator, Optional

from brain.config import get_settings
from brain.errors import (
    AllProvidersFailedError,
    ProviderError,
    ProviderUnavailableError,
    RateLimitError,
)
from brain.time_policy import inject_temporal_policy

from .anthropic_messages import AnthropicMessagesProvider
from .base import LLMProvider, ProviderResult, StreamEvent
from .bedrock_converse import BedrockConverseProvider
from .cohere_chat import CohereChatProvider
from .gemini_rest import GeminiProvider
from .huggingface import HuggingFaceProvider
from .model_catalog import MODEL_ALIASES, ModelCatalog, list_provider_models, resolve_model
from .ollama import OllamaProvider
from .openai_compatible import AzureOpenAIProvider, OpenAICompatibleProvider, VertexOpenAIProvider
from .openai_responses import OpenAIResponsesProvider
from .provider_overrides import (
    ProviderOverride,
    ProviderOverrides,
    ResolvedProviderSettings,
    resolve_provider_settings,
)
from .provider_registry import provider_specs
from .replicate import ReplicateProvider

logger = logging.getLogger(__name__)


ProviderFactory = Callable[[Optional[str]], LLMProvider]
_PROVIDER_FACTORIES: dict[str, ProviderFactory] = {}


def _failure_payload(name: str, exc: Exception) -> dict[str, str]:
    return {
        "provider": str(name),
        "error_type": type(exc).__name__,
        "error": str(exc),
    }


class ProviderChain(LLMProvider):
    """
    Provider chain with automatic failover.

    Tries each provider in order, skipping those that are cooling down.
    On failure, marks the provider for cooldown and tries the next one.
    """

    def __init__(
        self,
        providers: list[LLMProvider],
        cooldown_seconds: int = 60,
        retry_policy: Any = None,
    ):
        if not providers:
            raise ValueError("ProviderChain requires at least one provider")
        self._providers = providers
        self._cooldown_seconds = cooldown_seconds
        self._cooldown_until: dict[str, float] = {}
        self._failures: list[tuple[str, Exception]] = []
        self._retry_policy = retry_policy

    @property
    def name(self) -> str:
        names = [p.name for p in self._providers]
        return f"ProviderChain({', '.join(names)})"

    @property
    def providers(self) -> list[LLMProvider]:
        """Return list of providers in the chain."""
        return list(self._providers)

    def _is_cooling_down(self, provider: LLMProvider) -> bool:
        """Check if a provider is in cooldown."""
        until = self._cooldown_until.get(provider.name, 0)
        return time.time() < until

    def _mark_cooldown(self, provider: LLMProvider, exc: Exception) -> None:
        """Mark a provider for cooldown after failure."""
        cooldown = self._cooldown_seconds
        # Use retry_after from RateLimitError if available
        if isinstance(exc, RateLimitError) and exc.retry_after:
            cooldown = max(cooldown, int(exc.retry_after))
        self._cooldown_until[provider.name] = time.time() + cooldown

    def _is_retryable(self, exc: Exception) -> bool:
        """Check if an exception should trigger failover."""
        # Rate limits and unavailable errors should failover
        if isinstance(exc, (RateLimitError, ProviderUnavailableError)):
            return True
        # Non-retryable provider errors should not failover
        if isinstance(exc, ProviderError):
            return False
        # Other exceptions (network, timeout) should failover
        return True

    def generate(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
    ) -> ProviderResult:
        self._failures = []

        for provider in self._providers:
            if self._is_cooling_down(provider):
                self._failures.append(
                    (
                        provider.name,
                        ProviderUnavailableError(
                            f"Provider {provider.name} is cooling down",
                            provider=provider.name,
                            cooldown_until=self._cooldown_until.get(provider.name),
                        ),
                    )
                )
                continue

            try:
                if self._retry_policy is not None:
                    from brain.providers.retry import retry_with_backoff

                    result = retry_with_backoff(
                        provider.generate,
                        messages=messages,
                        tools=tools,
                        tool_choice=tool_choice,
                        stream=stream,
                        timeout_s=timeout_s,
                        policy=self._retry_policy,
                        logger=logger,
                        provider_name=provider.name,
                    )
                else:
                    result = provider.generate(
                        messages=messages,
                        tools=tools,
                        tool_choice=tool_choice,
                        stream=stream,
                        timeout_s=timeout_s,
                    )
                failures = [_failure_payload(name, exc) for name, exc in self._failures]
                if failures:
                    result.provider_failures.extend(failures)
                    result.degraded = True
                    result.degradation_reason = result.degradation_reason or "provider_failover"
                # Record which provider actually responded (critical for observability
                # when fallbacks fire — callers can inspect result.responding_provider).
                if not result.responding_provider:
                    result.responding_provider = provider.name
                return result
            except Exception as exc:
                self._failures.append((provider.name, exc))

                if self._is_retryable(exc):
                    self._mark_cooldown(provider, exc)
                    continue
                else:
                    # Non-retryable error, don't try other providers
                    raise

        raise AllProvidersFailedError(
            f"All {len(self._providers)} providers failed",
            failures=self._failures,
        )

    def generate_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        timeout_s: int = 60,
    ) -> Iterator[StreamEvent]:
        """Stream from the first available provider with automatic failover.

        If the chosen provider raises before yielding any events, the chain
        tries the next available provider.  Once a provider starts yielding
        events (i.e. a token has been emitted), the stream is committed to
        that provider — no mid-stream failover is attempted.
        """
        self._failures = []

        for provider in self._providers:
            if self._is_cooling_down(provider):
                self._failures.append(
                    (
                        provider.name,
                        ProviderUnavailableError(
                            f"Provider {provider.name} is cooling down",
                            provider=provider.name,
                            cooldown_until=self._cooldown_until.get(provider.name),
                        ),
                    )
                )
                continue

            started = False
            try:
                for event in provider.generate_stream(
                    messages=messages,
                    tools=tools,
                    tool_choice=tool_choice,
                    timeout_s=timeout_s,
                ):
                    if event.type in {"text_delta", "tool_call_start"}:
                        started = True
                    yield event
                return  # stream completed successfully
            except Exception as exc:
                self._failures.append((provider.name, exc))
                if started:
                    self._mark_cooldown(provider, exc)
                    yield StreamEvent(
                        type="done",
                        degraded=True,
                        degradation_reason="stream_interrupted",
                        provider_failures=[
                            _failure_payload(name, failure) for name, failure in self._failures
                        ],
                        partial=True,
                    )
                    return
                if self._is_retryable(exc):
                    self._mark_cooldown(provider, exc)
                    logger.warning(
                        "ProviderChain: streaming failed on %s (%s) — trying next",
                        provider.name,
                        exc,
                    )
                    continue
                raise

        raise AllProvidersFailedError(
            f"All {len(self._providers)} providers failed",
            failures=self._failures,
        )

    def get_failures(self) -> list[tuple[str, Exception]]:
        """Return failures from the last generate() call."""
        return list(self._failures)

    def reset_cooldowns(self) -> None:
        """Reset all provider cooldowns."""
        self._cooldown_until.clear()


class LocalEchoProvider(LLMProvider):
    """Fallback provider for offline/dev use."""

    def __init__(self, model: str = "local-echo"):
        self.model = model

    @property
    def name(self) -> str:
        return f"local:{self.model}"

    def generate(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
    ) -> ProviderResult:
        user_messages = [m.get("content", "") for m in messages if m.get("role") == "user"]
        prompt = user_messages[-1] if user_messages else ""
        return ProviderResult(
            text=(
                "Local provider mode is active. I can only provide a lightweight reply.\n"
                f"Your last prompt: {prompt}"
            ),
            degraded=True,
            degradation_reason="local_echo_provider",
        )


class TemporalPolicyProvider(LLMProvider):
    """Inject shared local-time prompt policy before delegating to a provider."""

    def __init__(self, provider: LLMProvider):
        self._provider = provider

    @property
    def __class__(self) -> type[LLMProvider]:
        """Expose the wrapped provider type for compatibility checks."""
        return self._provider.__class__

    def __getattr__(self, name: str) -> Any:
        return getattr(self._provider, name)

    @property
    def name(self) -> str:
        return self._provider.name

    def generate(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
    ) -> ProviderResult:
        return self._provider.generate(
            messages=inject_temporal_policy(messages, get_settings()),
            tools=tools,
            tool_choice=tool_choice,
            stream=stream,
            timeout_s=timeout_s,
        )

    def generate_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        timeout_s: int = 60,
    ) -> Iterator[StreamEvent]:
        yield from self._provider.generate_stream(
            messages=inject_temporal_policy(messages, get_settings()),
            tools=tools,
            tool_choice=tool_choice,
            timeout_s=timeout_s,
        )


def register_provider(name: str, factory: ProviderFactory) -> None:
    """Register or replace a provider factory."""
    _PROVIDER_FACTORIES[name.lower()] = factory


def reset_provider_registry() -> None:
    """Clear registered provider overrides so builtins can be re-registered cleanly."""
    _PROVIDER_FACTORIES.clear()


def _register_builtin_providers() -> None:
    _PROVIDER_FACTORIES.setdefault(
        "openai",
        lambda model: OpenAIResponsesProvider(model=model),
    )
    _PROVIDER_FACTORIES.setdefault(
        "gemini",
        lambda model: GeminiProvider(model=model or "gemini-2.0-flash"),
    )
    _PROVIDER_FACTORIES.setdefault(
        "anthropic",
        lambda model: AnthropicMessagesProvider(model=model),
    )
    _PROVIDER_FACTORIES.setdefault(
        "local",
        lambda model: LocalEchoProvider(model=model or "local-echo"),
    )
    _PROVIDER_FACTORIES.setdefault(
        "huggingface",
        lambda model: HuggingFaceProvider(model=model),
    )
    _PROVIDER_FACTORIES.setdefault(
        "hf",
        lambda model: HuggingFaceProvider(model=model),
    )
    _PROVIDER_FACTORIES.setdefault(
        "ollama",
        lambda model: OllamaProvider(model=model),
    )
    for spec in provider_specs().values():
        if spec.family == "openai_compatible":
            _PROVIDER_FACTORIES.setdefault(
                spec.name,
                lambda model, spec=spec: OpenAICompatibleProvider(spec, model=model),
            )
        elif spec.family == "azure_openai":
            _PROVIDER_FACTORIES.setdefault(
                spec.name,
                lambda model, spec=spec: AzureOpenAIProvider(spec, model=model),
            )
        elif spec.family == "bedrock":
            _PROVIDER_FACTORIES.setdefault(
                spec.name,
                lambda model, spec=spec: BedrockConverseProvider(spec, model=model),
            )
        elif spec.family == "cohere":
            _PROVIDER_FACTORIES.setdefault(
                spec.name,
                lambda model, spec=spec: CohereChatProvider(spec, model=model),
            )
        elif spec.family == "replicate":
            _PROVIDER_FACTORIES.setdefault(
                spec.name,
                lambda model, spec=spec: ReplicateProvider(spec, model=model),
            )
        elif spec.family == "vertex_openai":
            _PROVIDER_FACTORIES.setdefault(
                spec.name,
                lambda model, spec=spec: VertexOpenAIProvider(spec, model=model),
            )


def make_provider(provider_name: str, model: str | None) -> LLMProvider:
    _register_builtin_providers()
    if model is not None:
        model = resolve_model(model)
    provider = provider_name.lower()
    factory = _PROVIDER_FACTORIES.get(provider)
    if factory is not None:
        return TemporalPolicyProvider(factory(model))
    raise ValueError(f"Unknown provider: {provider_name}")


def make_provider_chain(
    provider_names: list[str],
    model: str | None = None,
    cooldown_seconds: int = 60,
) -> ProviderChain:
    """Create a ProviderChain from a list of provider names."""
    settings = get_settings()
    filtered_names = list(provider_names)
    if len(filtered_names) > 1 and not settings.resilience.allow_local_echo_fallback:
        filtered_names = [
            name for name in filtered_names if str(name or "").strip().lower() != "local"
        ]
    providers = [make_provider(name, model) for name in (filtered_names or provider_names)]
    return ProviderChain(providers, cooldown_seconds=cooldown_seconds)


__all__ = [
    "LLMProvider",
    "ProviderResult",
    "ProviderChain",
    "OpenAIResponsesProvider",
    "OpenAICompatibleProvider",
    "AzureOpenAIProvider",
    "VertexOpenAIProvider",
    "GeminiProvider",
    "AnthropicMessagesProvider",
    "BedrockConverseProvider",
    "CohereChatProvider",
    "HuggingFaceProvider",
    "OllamaProvider",
    "ReplicateProvider",
    "LocalEchoProvider",
    "register_provider",
    "reset_provider_registry",
    "make_provider",
    "make_provider_chain",
    "ModelCatalog",
    "list_provider_models",
    "resolve_model",
    "MODEL_ALIASES",
    "ProviderOverride",
    "ProviderOverrides",
    "ResolvedProviderSettings",
    "resolve_provider_settings",
]
