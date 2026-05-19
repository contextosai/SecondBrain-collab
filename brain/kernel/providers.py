"""Name-dispatch table for building kernel :class:`ModelCallFn`s.

Every concrete provider in :mod:`brain.providers` (Anthropic, OpenAI,
Ollama, Gemini, Bedrock, Cohere, HuggingFace) inherits the same
:class:`LLMProvider` interface — ``generate(messages, tools, ...) →
ProviderResult``. The slice-8 adapter
(:func:`make_model_call_fn`) is therefore *already* provider-agnostic;
this module is just the dispatch table that resolves a provider
*name* (the kind a CLI flag or YAML field carries) to the right
constructor, then hands the instance to
:func:`make_model_call_fn`.

Adding a new provider is one line in :data:`_PROVIDER_FACTORIES` —
no copy-paste of adapter code, no per-provider test module.

Example::

    from brain.kernel.providers import build_model_call_fn, list_known_providers
    from brain.kernel.runner import Runner

    fn = build_model_call_fn("ollama", model="qwen3.5:9b")
    result = await Runner.run(agent, "hi", model_call_fn=fn)

    print(list_known_providers())
    # → ['anthropic', 'bedrock', 'cohere', 'gemini', 'ollama',
    #    'openai', 'openai-responses']

Streaming variant::

    fn = build_model_call_fn("anthropic", streaming=True, on_delta=print)
    streamed = Runner.run_streamed(agent, "...", model_call_fn=fn)
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from brain.kernel.anthropic_adapter import (
    make_model_call_fn,
    make_streaming_model_call_fn,
)
from brain.kernel.runner import ModelCallFn

__all__ = [
    "ProviderUnknown",
    "build_model_call_fn",
    "list_known_providers",
    "register_provider",
]


class ProviderUnknown(KeyError):
    """Raised when ``provider`` doesn't match any registered factory."""


class _ProviderFactory(Protocol):
    """Builds an :class:`LLMProvider` instance from ``model`` + kwargs."""

    def __call__(self, *, model: str | None = None, **kwargs: Any) -> Any: ...


# ---------------------------------------------------------------------------
# Built-in factories
# ---------------------------------------------------------------------------


def _make_anthropic(*, model: str | None = None, **_: Any) -> Any:
    from brain.providers.anthropic_messages import AnthropicMessagesProvider

    return AnthropicMessagesProvider(model=model)


def _make_openai(*, model: str | None = None, **_: Any) -> Any:
    """OpenAI Chat Completions (legacy ``/v1/chat/completions``)."""
    from brain.providers.openai_compatible import OpenAICompatibleProvider
    from brain.providers.provider_registry import get_provider_spec

    spec = get_provider_spec("openai")
    if spec is None:
        raise ProviderUnknown("openai spec missing from provider_registry")
    return OpenAICompatibleProvider(spec=spec, model=model)


def _make_openai_responses(*, model: str | None = None, **_: Any) -> Any:
    """OpenAI Responses API."""
    from brain.providers.openai_responses import OpenAIResponsesProvider

    return OpenAIResponsesProvider(model=model)


def _make_ollama(*, model: str | None = None, host: str | None = None, **_: Any) -> Any:
    from brain.providers.ollama import OllamaProvider

    return OllamaProvider(model=model, host=host)


def _make_gemini(*, model: str | None = None, **_: Any) -> Any:
    from brain.providers.gemini_rest import GeminiProvider

    return GeminiProvider(model=model)


def _make_bedrock(*, model: str | None = None, **_: Any) -> Any:
    from brain.providers.bedrock_converse import BedrockConverseProvider
    from brain.providers.provider_registry import get_provider_spec

    spec = get_provider_spec("bedrock")
    if spec is None:
        raise ProviderUnknown("bedrock spec missing from provider_registry")
    return BedrockConverseProvider(spec=spec, model=model)


def _make_cohere(*, model: str | None = None, **_: Any) -> Any:
    from brain.providers.cohere_chat import CohereChatProvider
    from brain.providers.provider_registry import get_provider_spec

    spec = get_provider_spec("cohere")
    if spec is None:
        raise ProviderUnknown("cohere spec missing from provider_registry")
    return CohereChatProvider(spec=spec, model=model)


_PROVIDER_FACTORIES: dict[str, _ProviderFactory] = {
    "anthropic": _make_anthropic,
    "openai": _make_openai,
    "openai-responses": _make_openai_responses,
    "ollama": _make_ollama,
    "gemini": _make_gemini,
    "bedrock": _make_bedrock,
    "cohere": _make_cohere,
}


# ---------------------------------------------------------------------------
# Public surface
# ---------------------------------------------------------------------------


def list_known_providers() -> list[str]:
    """Sorted list of provider names :func:`build_model_call_fn` accepts."""
    return sorted(_PROVIDER_FACTORIES.keys())


def register_provider(name: str, factory: _ProviderFactory) -> None:
    """Register a custom provider name → factory.

    Useful for tests and for downstream packages that ship a new
    :class:`LLMProvider` and want it reachable from ``sb agent run
    --provider <name>``. Re-registering an existing name overwrites
    the previous factory.
    """
    key = name.strip().lower()
    if not key:
        raise ValueError("provider name must be non-empty")
    _PROVIDER_FACTORIES[key] = factory


def build_model_call_fn(
    name: str,
    *,
    model: str | None = None,
    streaming: bool = False,
    on_delta: Callable[[str], "None | Awaitable[None]"] | None = None,
    tool_choice: str = "auto",
    timeout_s: int = 60,
    thinking_budget_tokens: int = 0,
    system_cache_stable: bool = True,
    response_schema: dict[str, Any] | None = None,
    provider_kwargs: dict[str, Any] | None = None,
) -> ModelCallFn:
    """Build a :class:`ModelCallFn` for the named provider.

    Args:
        name: Provider name (e.g. ``"anthropic"``, ``"openai"``,
            ``"ollama"``). Case-insensitive.
        model: Override the provider's default model id.
        streaming: When ``True`` returns a streaming
            :class:`ModelCallFn` that forwards deltas to ``on_delta``.
            Ignored when ``on_delta`` is None *and* streaming would
            offer no benefit (caller can still use the returned fn).
        on_delta: Callback fired with each text chunk during streaming.
        tool_choice, timeout_s, thinking_budget_tokens,
        system_cache_stable, response_schema: passed through to
        :func:`make_model_call_fn` (or the streaming variant).
        provider_kwargs: Extra kwargs handed to the factory itself —
            e.g. ``{"host": "http://localhost:11434"}`` for Ollama.

    Raises:
        :class:`ProviderUnknown` if *name* is not registered.
    """
    key = (name or "").strip().lower()
    factory = _PROVIDER_FACTORIES.get(key)
    if factory is None:
        raise ProviderUnknown(f"unknown provider {name!r}; known: {list_known_providers()}")
    provider = factory(model=model, **(provider_kwargs or {}))
    if streaming:
        return make_streaming_model_call_fn(
            provider,
            on_delta=on_delta,
            tool_choice=tool_choice,
            timeout_s=timeout_s,
            system_cache_stable=system_cache_stable,
        )
    return make_model_call_fn(
        provider,
        tool_choice=tool_choice,
        timeout_s=timeout_s,
        thinking_budget_tokens=thinking_budget_tokens,
        system_cache_stable=system_cache_stable,
        response_schema=response_schema,
    )
