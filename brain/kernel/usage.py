"""Provider-neutral token/cost usage accounting.

Most providers report per-call usage as some shape like
``{"input_tokens": 123, "output_tokens": 45, "cache_read_input_tokens":
30, ...}``. This module normalises that into a flat :class:`Usage`
record with first-class fields for the things that matter for cost
estimation:

* ``input_tokens`` / ``output_tokens`` — basic counts
* ``cached_input_tokens`` — portion of input served from prompt cache
  (typically billed at ~10% of normal input)
* ``reasoning_tokens`` — extended-thinking output tokens for providers
  that bill them separately
* ``requests`` — the number of provider calls aggregated in this record
* ``per_request`` — optional list of per-request snapshots so callers
  who care about per-call cost can iterate

Math invariants are enforced in :meth:`Usage.add` so accumulation
across many calls keeps ``total_tokens == input_tokens + output_tokens``
and ``cached_input_tokens <= input_tokens``.

Cost helpers live alongside: :func:`estimate_cost_cents` takes a
:class:`Usage` plus a :class:`CostRates` (USD cents per 1k tokens) and
returns a float in cents. ``CostRates`` ships with no defaults — pass
the model-specific rates you actually use.

Example::

    from brain.kernel.usage import Usage, CostRates, estimate_cost_cents

    total = Usage()
    for response in calls:
        total.add(Usage.from_call(
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            cached_input_tokens=response.usage.cache_read_input_tokens or 0,
        ))

    rates = CostRates(in_cents_per_1k=0.30, out_cents_per_1k=1.50, cached_in_cents_per_1k=0.03)
    print(f"this run cost ~{estimate_cost_cents(total, rates):.2f}c")
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

__all__ = [
    "CostRates",
    "RequestUsage",
    "Usage",
    "cost_rates_from_catalog",
    "cost_rates_from_model_info",
    "estimate_cost_cents",
]


@dataclass
class RequestUsage:
    """Usage for a single provider call."""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    reasoning_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def to_dict(self) -> dict[str, int]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "total_tokens": self.total_tokens,
        }


@dataclass
class Usage:
    """Aggregate provider usage over zero or more calls."""

    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    reasoning_tokens: int = 0
    per_request: list[RequestUsage] = field(default_factory=list)

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------

    @classmethod
    def from_call(
        cls,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cached_input_tokens: int = 0,
        reasoning_tokens: int = 0,
    ) -> "Usage":
        """Build a single-request Usage record."""
        req = RequestUsage(
            input_tokens=max(0, int(input_tokens)),
            output_tokens=max(0, int(output_tokens)),
            cached_input_tokens=min(max(0, int(cached_input_tokens)), max(0, int(input_tokens))),
            reasoning_tokens=max(0, int(reasoning_tokens)),
        )
        usage = cls(
            requests=1,
            input_tokens=req.input_tokens,
            output_tokens=req.output_tokens,
            cached_input_tokens=req.cached_input_tokens,
            reasoning_tokens=req.reasoning_tokens,
        )
        usage.per_request.append(req)
        return usage

    # ------------------------------------------------------------------
    # Derived
    # ------------------------------------------------------------------

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def uncached_input_tokens(self) -> int:
        return max(0, self.input_tokens - self.cached_input_tokens)

    # ------------------------------------------------------------------
    # Mutation
    # ------------------------------------------------------------------

    def add(self, other: "Usage") -> "Usage":
        """Aggregate *other* into ``self`` in place; returns ``self``."""
        if not isinstance(other, Usage):
            raise TypeError(f"add() requires a Usage, got {type(other).__name__}")
        self.requests += other.requests
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cached_input_tokens += other.cached_input_tokens
        self.reasoning_tokens += other.reasoning_tokens
        # Enforce the invariant under accumulation.
        if self.cached_input_tokens > self.input_tokens:
            self.cached_input_tokens = self.input_tokens
        if other.per_request:
            self.per_request.extend(other.per_request)
        elif other.requests == 1 and other.total_tokens > 0:
            self.per_request.append(
                RequestUsage(
                    input_tokens=other.input_tokens,
                    output_tokens=other.output_tokens,
                    cached_input_tokens=other.cached_input_tokens,
                    reasoning_tokens=other.reasoning_tokens,
                )
            )
        return self

    def __add__(self, other: "Usage") -> "Usage":
        """Return a new aggregated Usage without mutating either operand."""
        merged = Usage(
            requests=self.requests,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            cached_input_tokens=self.cached_input_tokens,
            reasoning_tokens=self.reasoning_tokens,
            per_request=list(self.per_request),
        )
        merged.add(other)
        return merged

    # ------------------------------------------------------------------
    # Serialisation
    # ------------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "requests": self.requests,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "total_tokens": self.total_tokens,
            "per_request": [r.to_dict() for r in self.per_request],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Usage":
        usage = cls(
            requests=int(data.get("requests", 0)),
            input_tokens=int(data.get("input_tokens", 0)),
            output_tokens=int(data.get("output_tokens", 0)),
            cached_input_tokens=int(data.get("cached_input_tokens", 0)),
            reasoning_tokens=int(data.get("reasoning_tokens", 0)),
        )
        for entry in data.get("per_request", []):
            usage.per_request.append(
                RequestUsage(
                    input_tokens=int(entry.get("input_tokens", 0)),
                    output_tokens=int(entry.get("output_tokens", 0)),
                    cached_input_tokens=int(entry.get("cached_input_tokens", 0)),
                    reasoning_tokens=int(entry.get("reasoning_tokens", 0)),
                )
            )
        return usage


# ---------------------------------------------------------------------------
# Cost estimation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CostRates:
    """Per-1k-token cost rates in USD cents.

    ``cached_in_cents_per_1k`` defaults to ``None`` meaning "treat
    cached input at full rate"; pass an explicit number (typically
    ~10% of the normal rate) to model prompt-cache pricing.
    """

    in_cents_per_1k: float
    out_cents_per_1k: float
    cached_in_cents_per_1k: float | None = None
    reasoning_cents_per_1k: float | None = None


def estimate_cost_cents(usage: Usage, rates: CostRates) -> float:
    """Estimate the cost in USD cents for *usage* at *rates*."""
    cached_rate = (
        rates.cached_in_cents_per_1k
        if rates.cached_in_cents_per_1k is not None
        else rates.in_cents_per_1k
    )
    reasoning_rate = (
        rates.reasoning_cents_per_1k
        if rates.reasoning_cents_per_1k is not None
        else rates.out_cents_per_1k
    )
    cost = 0.0
    cost += usage.uncached_input_tokens * rates.in_cents_per_1k / 1000.0
    cost += usage.cached_input_tokens * cached_rate / 1000.0
    cost += usage.output_tokens * rates.out_cents_per_1k / 1000.0
    cost += usage.reasoning_tokens * reasoning_rate / 1000.0
    return cost


# ---------------------------------------------------------------------------
# Catalog-backed rate lookup
# ---------------------------------------------------------------------------


def _usd_per_1m_to_cents_per_1k(value: float | None) -> float | None:
    """Convert ``USD / 1M tokens`` (catalog units) to ``cents / 1k tokens``
    (this module's units).

    ``$X per 1,000,000 tokens`` == ``X * 100 cents per 1,000,000 tokens``
    == ``X / 10 cents per 1,000 tokens``. Returns None when the input
    is None so the "no data" signal propagates cleanly.
    """
    if value is None:
        return None
    return float(value) / 10.0


def cost_rates_from_model_info(model_info: "Any") -> CostRates | None:
    """Build :class:`CostRates` directly from a :class:`ModelInfo`.

    Returns ``None`` when the model lists no input *or* no output
    cost — both must be known for an estimate to be meaningful, and
    we'd rather decline to bill than report a misleading number.

    Imported lazily to avoid a top-level circular dependency: usage
    is consumed by anthropic_adapter which is consumed by
    provider_registry callers; the registry imports usage.
    """

    in_per_1m = getattr(model_info, "cost_per_1m_input_tokens", None)
    out_per_1m = getattr(model_info, "cost_per_1m_output_tokens", None)
    if in_per_1m is None or out_per_1m is None:
        return None
    cached_per_1m = getattr(model_info, "cost_per_1m_cached_input_tokens", None)
    return CostRates(
        in_cents_per_1k=_usd_per_1m_to_cents_per_1k(in_per_1m) or 0.0,
        out_cents_per_1k=_usd_per_1m_to_cents_per_1k(out_per_1m) or 0.0,
        cached_in_cents_per_1k=_usd_per_1m_to_cents_per_1k(cached_per_1m),
    )


def cost_rates_from_catalog(
    provider_name: str,
    model_id: str,
    *,
    registry: "Any | None" = None,
) -> CostRates | None:
    """Look up ``(provider, model)`` in the catalog and return rates.

    Args:
        provider_name: e.g. ``"anthropic"``, ``"openai"``.
        model_id: Canonical id or alias.
        registry: Optional :class:`ProviderRegistry`; defaults to the
            process singleton. Lets tests inject a fresh registry.

    Returns:
        :class:`CostRates` when the model is catalogued *and* both
        input + output costs are known; ``None`` otherwise. Callers
        falling back to :func:`estimate_cost_cents` should branch on
        the None and either skip billing or use their own rates.
    """

    # Late import: provider_registry pulls in profile_home which
    # touches the filesystem at import time of its default singleton.
    # Keeping the import lazy means simple usage tests don't pay that
    # cost.
    from brain.kernel.provider_registry import get_default_registry

    reg = registry if registry is not None else get_default_registry()
    resolved = reg.resolve_model(provider_name, model_id)
    if resolved is None:
        return None
    _, model_info = resolved
    return cost_rates_from_model_info(model_info)
