"""Typed catalog of provider + model metadata.

Today the kernel dispatch table
(:mod:`brain.kernel.providers.build_model_call_fn`) knows *how* to
build an :class:`LLMProvider` from a name, but it has no structured
view of what each provider/model can *do* — context window, vision
support, pricing, sane retry defaults, the env var that holds the
key. That metadata is scattered across:

* :mod:`brain.providers.provider_registry` (env vars, default api
  bases, model defaults)
* :mod:`brain.providers.cost` (per-million-token pricing)
* per-adapter constants (Anthropic's ``SB_ANTHROPIC_MAX_TOKENS=2048``)

Three audit-flagged failures trace to that fragmentation:

* The ``openai-responses`` adapter crashed because it was passed
  kwargs it didn't understand (no per-provider capability info to
  filter them).
* :class:`Usage` cost-estimation requires callers to manually build
  :class:`CostRates` per model — easy to forget, easy to mis-key.
* Curator sweep policy is one-size-fits-all even though a 200K-token
  context-window model wants different rules from an 8K one.

This module gives the kernel one frozen, hashable dataclass per
*provider* and per *model variant* so all the above can read from
one place. Built-in defaults live in
``contracts/model_providers.builtin.toml`` and are loaded into the
:class:`~brain.kernel.provider_registry.ProviderRegistry`; users can
overlay extra entries from ``~/.secondbrain/model_providers.toml``.

Design choices:

* **Frozen + hashable.** Catalog entries are read-mostly and
  shared across threads — freezing makes accidental mutation
  impossible and lets the registry cache lookups.
* **Closed string sets via :data:`typing.Literal`.** ``wire_api`` and
  ``auth_kind`` enumerate the shapes the kernel *currently* knows
  how to dispatch; opening these up speculatively would mean
  validating against an empty allow-list.
* **No speculative fields.** Every field in :class:`ProviderInfo`
  and :class:`ModelInfo` has at least one current consumer
  (provider dispatch, usage tracker, curator, anthropic adapter).
* **Honest unknowns.** Pricing fields are ``None``-able. A None
  cost says "this model is not catalogued" and downstream code
  declines to bill rather than silently billing $0.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any, Literal

__all__ = [
    "AuthKind",
    "ModelCapabilities",
    "ModelInfo",
    "ProviderInfo",
    "ProviderRetryPolicy",
    "WireApi",
]


WireApi = Literal["messages", "responses", "chat_completions", "raw_http"]
"""Wire protocol the provider speaks.

* ``messages``        — Anthropic Messages API shape.
* ``responses``       — OpenAI /v1/responses (new Responses API).
* ``chat_completions``— OpenAI-compatible /v1/chat/completions (the
  long tail of OpenAI-compatible providers — Groq, Together,
  Fireworks, Cerebras, vLLM, etc.).
* ``raw_http``        — provider speaks a bespoke shape (e.g.
  Bedrock Converse, Gemini REST). The adapter takes responsibility
  for translation.
"""


AuthKind = Literal["api_key", "oauth", "aws_sigv4", "none"]
"""How the provider authenticates an HTTP request.

* ``api_key``    — bearer/x-api-key header from an env var.
* ``oauth``      — short-lived token issued by a flow (refresh logic
  lives in the provider, not in the catalog).
* ``aws_sigv4``  — AWS SigV4 request signing (Bedrock).
* ``none``       — anonymous (local Ollama, dev gateways).
"""


# ---------------------------------------------------------------------------
# Capabilities
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ModelCapabilities:
    """What a model supports.

    Default values are the *safe minimum* a chat-style LLM is assumed
    to support — text-only streaming with tool use. Callers gate
    optional features by checking the matching boolean and fall back
    to a less-capable model when False.
    """

    vision: bool = False
    """Accepts image inputs."""

    streaming: bool = True
    """Provider supports ``generate_stream``."""

    thinking: bool = False
    """Extended thinking / reasoning tokens billed separately."""

    tool_use: bool = True
    """Provider can be given function-calling tools."""

    parallel_tool_use: bool = True
    """Multiple tool calls per response are allowed (otherwise the
    runner must serialise tool waves)."""

    json_mode: bool = True
    """``response_format`` can request JSON output."""

    structured_output: bool = False
    """Accepts a JSON schema and validates the response against it
    (``response_format=json_schema`` or ``response_schema``)."""

    prompt_caching: bool = False
    """Provider supports cache breakpoints / ephemeral prefix
    caching (Anthropic ``cache_control``, OpenAI prompt caching)."""

    web_search: bool = False
    """Provider exposes a built-in web-search tool (Perplexity,
    Gemini grounding, etc.)."""

    def to_dict(self) -> dict[str, bool]:
        """Stable dict form for serialisation/logging."""
        return {f.name: getattr(self, f.name) for f in fields(self)}


# ---------------------------------------------------------------------------
# Retry policy
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProviderRetryPolicy:
    """Provider-specific retry defaults.

    Used by the kernel's :class:`~brain.kernel.retry_policy.ModelRetryPolicy`
    when the caller hasn't supplied its own.

    All caps and timeouts are honoured by the upstream
    ``NormalizedModelError`` retry loop; values here are *defaults*,
    not enforced ceilings.
    """

    request_max_retries: int = 4
    """Total attempts for a one-shot HTTP request (excluding the
    initial call)."""

    stream_max_retries: int = 4
    """Reconnect attempts when a streaming response drops."""

    stream_idle_timeout_ms: int = 300_000
    """Wall-clock ms of stream silence before treating the connection
    as dead."""

    base_backoff_ms: int = 500
    """First backoff delay between retries."""

    backoff_multiplier: float = 2.0
    """Exponential factor applied to ``base_backoff_ms`` each retry."""

    max_backoff_ms: int = 60_000
    """Ceiling for the backoff sleep."""


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ModelInfo:
    """A specific model variant within a provider.

    A model is the smallest unit the kernel dispatches against:
    ``claude-opus-4-7``, ``gpt-5.5``, ``gemini-2.5-pro``. Two
    variants of the same family (Opus vs Sonnet, Pro vs Flash) are
    separate :class:`ModelInfo` entries — they have different
    context windows and different costs.

    All cost fields are *USD per 1,000,000 tokens*; ``None`` means
    "not catalogued" and downstream code should skip billing rather
    than silently report $0.
    """

    id: str
    """Canonical id used in API calls (e.g. ``claude-opus-4-7``)."""

    family: str
    """Coarse grouping for routing predicates (``opus`` / ``sonnet``
    / ``haiku`` / ``gpt-5`` / ``flash`` / …)."""

    max_context_window: int = 128_000
    """Total input+output tokens the model accepts in one call."""

    max_output_tokens: int = 4_096
    """Default ``max_tokens`` cap when the caller doesn't supply
    one. Provider may allow a higher value with the right kwarg."""

    cost_per_1m_input_tokens: float | None = None
    cost_per_1m_cached_input_tokens: float | None = None
    cost_per_1m_output_tokens: float | None = None

    capabilities: ModelCapabilities = field(default_factory=ModelCapabilities)

    aliases: tuple[str, ...] = ()
    """Other names this model resolves under (``"opus"`` →
    ``claude-opus-4-7``). Resolution is case-insensitive."""

    deprecated: bool = False
    """Set True for sunset models so routers can avoid them
    automatically."""

    notes: str | None = None
    """Free-form caveat shown in tooling — typically why a field is
    ``None`` or a deprecation date."""

    def matches(self, name: str) -> bool:
        """Case-insensitive match on :attr:`id` or any alias."""
        if not name:
            return False
        needle = name.strip().lower()
        if not needle:
            return False
        if self.id.lower() == needle:
            return True
        return any(alias.lower() == needle for alias in self.aliases)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "family": self.family,
            "max_context_window": self.max_context_window,
            "max_output_tokens": self.max_output_tokens,
            "cost_per_1m_input_tokens": self.cost_per_1m_input_tokens,
            "cost_per_1m_cached_input_tokens": self.cost_per_1m_cached_input_tokens,
            "cost_per_1m_output_tokens": self.cost_per_1m_output_tokens,
            "capabilities": self.capabilities.to_dict(),
            "aliases": list(self.aliases),
            "deprecated": self.deprecated,
            "notes": self.notes,
        }


# ---------------------------------------------------------------------------
# Provider
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProviderInfo:
    """One provider's static metadata + its catalogued models."""

    name: str
    """Stable lowercase id matching
    :func:`brain.kernel.providers.list_known_providers` entries
    (``"anthropic"``, ``"openai"``, ``"bedrock"``…)."""

    display_name: str = ""
    """Human-readable name for UIs / logs."""

    base_url: str | None = None
    """Default API base. ``None`` when the provider has no canonical
    public endpoint (Bedrock, vLLM, Azure)."""

    env_key: str | None = None
    """Primary env var holding the API key. ``None`` for ``auth_kind``
    other than ``api_key``."""

    env_key_instructions: str | None = None
    """One-line hint shown when the env var is missing — typically
    the dashboard URL where the user obtains a key."""

    wire_api: WireApi = "messages"
    auth_kind: AuthKind = "api_key"

    retry: ProviderRetryPolicy = field(default_factory=ProviderRetryPolicy)

    http_headers: dict[str, str] = field(default_factory=dict)
    """Static HTTP headers sent on every request (e.g. an API
    version header)."""

    env_http_headers: dict[str, str] = field(default_factory=dict)
    """``header_name → env_var``. Header is emitted only when the
    env var is set and non-empty."""

    models: dict[str, ModelInfo] = field(default_factory=dict)
    """Catalogued models keyed by canonical id."""

    default_model: str | None = None
    """Model id used when no override is supplied. Must appear in
    :attr:`models`."""

    supports_websockets: bool = False
    """Provider can serve responses over the WebSocket transport — only a
    couple of providers use this."""

    # ------------------------------------------------------------------
    # Lookup
    # ------------------------------------------------------------------

    def get_model(self, model_id: str) -> ModelInfo | None:
        """Resolve *model_id* by canonical id or alias.

        Case-insensitive. Returns ``None`` for unknown ids so callers
        can fall back to provider defaults without try/except.
        """

        if not model_id:
            return None
        needle = model_id.strip().lower()
        if not needle:
            return None
        # Fast path: exact id match.
        for stored_id, info in self.models.items():
            if stored_id.lower() == needle:
                return info
        # Alias scan.
        for info in self.models.values():
            if any(alias.lower() == needle for alias in info.aliases):
                return info
        return None

    def list_models(self) -> list[str]:
        """Canonical model ids in stable (sorted) order."""
        return sorted(self.models.keys())

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def validate(self) -> list[str]:
        """Return a list of human-readable issues; empty list means OK.

        Errors (hard failures the registry refuses on insert):

        * ``default_model`` not present in :attr:`models`.
        * A model's ``cost_per_1m_cached_input_tokens`` exceeds its
          ``cost_per_1m_input_tokens`` (would mean cache is more
          expensive than the wire — almost certainly a data bug).
        * ``max_output_tokens > max_context_window``.

        The list contains all issues so a caller can surface them at
        once instead of fixing one and rerunning.
        """

        issues: list[str] = []

        if not self.name or not self.name.strip():
            issues.append("provider.name must be a non-empty string")

        if self.default_model is not None and self.default_model not in self.models:
            issues.append(
                f"provider {self.name!r}: default_model "
                f"{self.default_model!r} not in models {sorted(self.models)!r}"
            )

        if self.auth_kind == "api_key" and not self.env_key:
            # Warning category — but warnings go into the same list so
            # operators see them.
            issues.append(f"provider {self.name!r}: auth_kind='api_key' but no env_key set")

        for model_id, model in self.models.items():
            if model_id != model.id:
                issues.append(
                    f"provider {self.name!r}: models[{model_id!r}].id is "
                    f"{model.id!r} — keys must match the canonical id"
                )
            in_cost = model.cost_per_1m_input_tokens
            cached_cost = model.cost_per_1m_cached_input_tokens
            if in_cost is not None and cached_cost is not None and cached_cost > in_cost:
                issues.append(
                    f"provider {self.name!r}: model {model.id!r} cached input "
                    f"cost ({cached_cost}) > uncached input cost ({in_cost})"
                )
            if model.max_output_tokens > model.max_context_window:
                issues.append(
                    f"provider {self.name!r}: model {model.id!r} max_output_tokens "
                    f"({model.max_output_tokens}) > max_context_window "
                    f"({model.max_context_window})"
                )

        return issues

    # ------------------------------------------------------------------
    # Serialisation
    # ------------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "display_name": self.display_name,
            "base_url": self.base_url,
            "env_key": self.env_key,
            "env_key_instructions": self.env_key_instructions,
            "wire_api": self.wire_api,
            "auth_kind": self.auth_kind,
            "retry": {f.name: getattr(self.retry, f.name) for f in fields(self.retry)},
            "http_headers": dict(self.http_headers),
            "env_http_headers": dict(self.env_http_headers),
            "models": {mid: m.to_dict() for mid, m in self.models.items()},
            "default_model": self.default_model,
            "supports_websockets": self.supports_websockets,
        }
