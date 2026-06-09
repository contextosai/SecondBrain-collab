"""Per-model cost estimation for the provider layer.

Usage:
    from brain.providers.cost import estimate_cost_usd_cents, MODEL_PRICING, PricingEntry
    cents = estimate_cost_usd_cents("claude-sonnet-4-6", input_tokens=1000, output_tokens=200)
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PricingEntry:
    """Per-million-token pricing in USD.

    ``cache_write_per_mtok`` is the rate for the default 5-minute ephemeral
    cache (Anthropic: 1.25x input). ``cache_write_per_mtok_1h`` is the rate
    for the 1-hour extended TTL (Anthropic: 2x input). Set to 0.0 for
    providers that do not support the 1h tier.
    """

    input_per_mtok: float  # cost per 1M input tokens, USD
    output_per_mtok: float  # cost per 1M output tokens, USD
    cache_read_per_mtok: float = 0.0
    cache_write_per_mtok: float = 0.0
    cache_write_per_mtok_1h: float = 0.0


# Keyed by full model ID (lowercase). Use prefix matching for versioned models.
MODEL_PRICING: dict[str, PricingEntry] = {
    # OpenAI GPT-5 family
    "gpt-5.5": PricingEntry(5.0, 30.0, 0.50, 0.0),
    "gpt-5.4-mini": PricingEntry(0.75, 4.50, 0.075, 0.0),
    "gpt-5.4": PricingEntry(2.50, 15.0, 0.25, 0.0),
    "gpt-5.2-pro": PricingEntry(21.0, 168.0, 0.0, 0.0),
    "gpt-5-pro": PricingEntry(15.0, 120.0, 0.0, 0.0),
    "gpt-5.2": PricingEntry(1.75, 14.0, 0.175, 0.0),
    "gpt-5.1": PricingEntry(1.25, 10.0, 0.125, 0.0),
    "gpt-5-mini": PricingEntry(0.25, 2.0, 0.025, 0.0),
    "gpt-5-nano": PricingEntry(0.05, 0.40, 0.005, 0.0),
    "gpt-5": PricingEntry(1.25, 10.0, 0.125, 0.0),
    # OpenAI GPT-4.1 family
    "gpt-4.1-mini": PricingEntry(0.40, 1.60, 0.10, 0.0),
    "gpt-4.1-nano": PricingEntry(0.10, 0.40, 0.025, 0.0),
    "gpt-4.1": PricingEntry(2.0, 8.0, 0.50, 0.0),
    # Anthropic Claude 4.x — 5m cache write = 1.25x input, 1h = 2x input
    "claude-opus-4-8": PricingEntry(5.0, 25.0, 0.50, 6.25, 10.0),
    "claude-opus-4-7": PricingEntry(5.0, 25.0, 0.50, 6.25, 10.0),
    "claude-opus-4-6": PricingEntry(15.0, 75.0, 1.50, 18.75, 30.0),
    "claude-sonnet-4-6": PricingEntry(3.0, 15.0, 0.30, 3.75, 6.0),
    "claude-haiku-4-5": PricingEntry(0.80, 4.0, 0.08, 1.0, 1.60),
    "claude-opus": PricingEntry(5.0, 25.0, 0.50, 6.25, 10.0),
    "claude-sonnet": PricingEntry(3.0, 15.0, 0.30, 3.75, 6.0),
    "claude-haiku": PricingEntry(0.80, 4.0, 0.08, 1.0, 1.60),
    # Anthropic Claude 3.x (legacy)
    "claude-3-opus": PricingEntry(15.0, 75.0, 1.50, 18.75, 30.0),
    "claude-3-7-sonnet": PricingEntry(3.0, 15.0, 0.30, 3.75, 6.0),
    "claude-3-5-sonnet": PricingEntry(3.0, 15.0, 0.30, 3.75, 6.0),
    "claude-3-5-haiku": PricingEntry(0.80, 4.0, 0.08, 1.0, 1.60),
    "claude-3-haiku": PricingEntry(0.25, 1.25, 0.03, 0.30, 0.50),
    # OpenAI GPT-4 family
    "gpt-4o": PricingEntry(2.50, 10.0, 1.25, 0.0),
    "gpt-4o-mini": PricingEntry(0.15, 0.60, 0.075, 0.0),
    "gpt-4-turbo": PricingEntry(10.0, 30.0, 0.0, 0.0),
    "gpt-4": PricingEntry(30.0, 60.0, 0.0, 0.0),
    "gpt-3.5-turbo": PricingEntry(0.50, 1.50, 0.0, 0.0),
    "o1": PricingEntry(15.0, 60.0, 0.0, 0.0),
    "o3": PricingEntry(10.0, 40.0, 2.50, 0.0),
    "o3-mini": PricingEntry(1.10, 4.40, 0.275, 0.0),
    "o4-mini": PricingEntry(1.10, 4.40, 0.275, 0.0),
    "gpt-oss-120b": PricingEntry(0.15, 0.60, 0.0, 0.0),
    "gpt-oss-20b": PricingEntry(0.075, 0.30, 0.0, 0.0),
    # Google Gemini. Tiered long-context pricing is approximated with the
    # standard <=200k-token text/image/video rates.
    "gemini-3.1-pro-preview": PricingEntry(2.0, 12.0, 0.20, 0.0),
    "gemini-3.1-flash-lite-preview": PricingEntry(0.25, 1.50, 0.025, 0.0),
    "gemini-3-flash-preview": PricingEntry(0.50, 3.0, 0.05, 0.0),
    "gemini-2.5-pro": PricingEntry(1.25, 10.0, 0.125, 0.0),
    "gemini-2.5-flash-lite": PricingEntry(0.10, 0.40, 0.01, 0.0),
    "gemini-2.5-flash": PricingEntry(0.30, 2.50, 0.03, 0.0),
    "gemini-2.0-flash": PricingEntry(0.10, 0.40, 0.025, 0.0),
    "gemini-2.0-flash-lite": PricingEntry(0.0375, 0.15, 0.0, 0.0),
    "gemini-1.5-pro": PricingEntry(1.25, 5.0, 0.3125, 0.0),
    "gemini-1.5-flash": PricingEntry(0.075, 0.30, 0.01875, 0.0),
    "gemini-flash": PricingEntry(0.30, 2.50, 0.03, 0.0),
    "gemini": PricingEntry(0.30, 2.50, 0.03, 0.0),
    # Cohere Command generation models
    "command-a": PricingEntry(2.50, 10.0, 0.0, 0.0),
    "command-r-plus": PricingEntry(2.50, 10.0, 0.0, 0.0),
    "command-r": PricingEntry(0.15, 0.60, 0.0, 0.0),
    "command-light": PricingEntry(0.30, 0.60, 0.0, 0.0),
    "command": PricingEntry(1.0, 2.0, 0.0, 0.0),
    "aya": PricingEntry(0.50, 1.50, 0.0, 0.0),
    # Mistral text/chat models
    "mistral-large-2512": PricingEntry(0.50, 1.50, 0.0, 0.0),
    "mistral-large-3": PricingEntry(0.50, 1.50, 0.0, 0.0),
    "mistral-large": PricingEntry(0.50, 1.50, 0.0, 0.0),
    "mistral-medium-3-5": PricingEntry(1.50, 7.50, 0.0, 0.0),
    "mistral-medium-2505": PricingEntry(0.40, 2.0, 0.0, 0.0),
    "mistral-medium": PricingEntry(0.40, 2.0, 0.0, 0.0),
    "mistral-small-2506": PricingEntry(0.10, 0.30, 0.0, 0.0),
    "mistral-small": PricingEntry(0.10, 0.30, 0.0, 0.0),
    "ministral-14b": PricingEntry(0.20, 0.20, 0.0, 0.0),
    "ministral-8b": PricingEntry(0.15, 0.15, 0.0, 0.0),
    "ministral-3b": PricingEntry(0.10, 0.10, 0.0, 0.0),
    "mistral-nemo": PricingEntry(0.15, 0.15, 0.0, 0.0),
    "open-mistral-nemo": PricingEntry(0.15, 0.15, 0.0, 0.0),
    "codestral": PricingEntry(0.20, 0.60, 0.0, 0.0),
    # xAI Grok, best-effort static table.
    "grok-4.3": PricingEntry(1.25, 2.50, 0.20, 0.0),
    "grok-3-mini": PricingEntry(0.30, 0.50, 0.075, 0.0),
    "grok-3": PricingEntry(3.0, 15.0, 0.75, 0.0),
    # Search/reasoning API models exposed through OpenAI-compatible routers.
    "sonar-pro": PricingEntry(3.0, 15.0, 0.0, 0.0),
    "parasail-deepseek-r1": PricingEntry(0.0, 0.0, 0.0, 0.0),
    # Local / free models
    "local-echo": PricingEntry(0.0, 0.0),
    "local": PricingEntry(0.0, 0.0),
    "qwen": PricingEntry(0.0, 0.0),
    "ollama": PricingEntry(0.0, 0.0),
}


_DOT_VENDOR_PREFIXES = {
    "af",
    "ai21",
    "amazon",
    "anthropic",
    "apac",
    "ca",
    "cohere",
    "deepseek",
    "eu",
    "global",
    "google",
    "me",
    "meta",
    "mistral",
    "openai",
    "qwen",
    "sa",
    "us",
    "writer",
    "xai",
}


def _pricing_candidates(model_id: str) -> list[str]:
    """Return normalized model IDs for direct, router, and cloud-provider names."""
    raw = model_id.lower().strip()
    if not raw:
        return []

    candidates: list[str] = []

    def add(value: str) -> None:
        value = value.strip().strip("/")
        if value and value not in candidates:
            candidates.append(value)

    add(raw)

    if "/models/" in raw:
        add(raw.rsplit("/models/", 1)[-1])
    if raw.startswith("models/"):
        add(raw.split("/", 1)[1])
    if "/" in raw:
        add(raw.rsplit("/", 1)[-1])

    dot_value = raw
    for _ in range(3):
        prefix, sep, remainder = dot_value.partition(".")
        if sep and prefix in _DOT_VENDOR_PREFIXES and remainder:
            add(remainder)
            dot_value = remainder
            continue
        break

    return candidates


def _lookup_pricing(model_id: str) -> PricingEntry | None:
    """Exact match, then prefix match (longest prefix wins)."""
    candidates = _pricing_candidates(model_id)
    for key in candidates:
        if key in MODEL_PRICING:
            return MODEL_PRICING[key]
    # prefix: find longest matching key
    best = None
    best_len = 0
    for key in candidates:
        for k, v in MODEL_PRICING.items():
            if key.startswith(k) and len(k) > best_len:
                best = v
                best_len = len(k)
    return best


def estimate_cost_usd_cents(
    model_id: str,
    *,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    cache_write_ttl: str = "5m",
) -> float:
    """Return estimated cost in USD cents. Returns 0.0 for unknown models.

    ``cache_write_ttl`` is ``"5m"`` (Anthropic default, 1.25x input) or
    ``"1h"`` (extended TTL, 2x input). Unknown values fall back to 5m.
    """
    entry = _lookup_pricing(model_id)
    if entry is None:
        return 0.0
    mtok = 1_000_000
    if cache_write_ttl == "1h" and entry.cache_write_per_mtok_1h > 0:
        write_rate = entry.cache_write_per_mtok_1h
    else:
        write_rate = entry.cache_write_per_mtok
    cost_usd = (
        (input_tokens / mtok) * entry.input_per_mtok
        + (output_tokens / mtok) * entry.output_per_mtok
        + (cache_read_tokens / mtok) * entry.cache_read_per_mtok
        + (cache_write_tokens / mtok) * write_rate
    )
    return cost_usd * 100  # convert to cents


def estimate_cost_usd(
    model_id: str,
    *,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    cache_write_ttl: str = "5m",
) -> float:
    """Return estimated cost in USD."""
    return (
        estimate_cost_usd_cents(
            model_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_write_tokens=cache_write_tokens,
            cache_write_ttl=cache_write_ttl,
        )
        / 100
    )
