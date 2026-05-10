"""Session cost tracking for chat conversations."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from brain.providers.cost import MODEL_PRICING, estimate_cost_usd

# Compatibility view of the centralized provider pricing table.
# Values are per-1K-token input/output costs, derived from per-1M provider pricing.
PRICING: dict[str, tuple[float, float]] = {
    model: (entry.input_per_mtok / 1000, entry.output_per_mtok / 1000)
    for model, entry in MODEL_PRICING.items()
}


@dataclass
class CostSummary:
    """Snapshot of session cost metrics."""

    total_input_tokens: int
    total_output_tokens: int
    total_cost_usd: float
    turns: int
    tool_calls: int
    elapsed_s: float
    avg_cost_per_turn: float
    total_cache_read_tokens: int = 0
    total_cache_creation_tokens: int = 0


@dataclass
class SessionCostTracker:
    """Tracks cumulative token usage and estimated cost for a chat session."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    tool_calls: int = 0
    turns: int = 0
    total_cost_usd: float = 0.0
    _start_time: float = field(default_factory=time.monotonic)
    _model: str = ""

    def record_turn(
        self,
        input_toks: int,
        output_toks: int,
        model: str = "",
        *,
        cache_read_tokens: int = 0,
        cache_creation_tokens: int = 0,
        cost_usd: float | None = None,
    ) -> float:
        """Record a turn's token usage. Returns the cost delta for this turn."""
        self.input_tokens += max(0, int(input_toks or 0))
        self.output_tokens += max(0, int(output_toks or 0))
        self.cache_read_tokens += max(0, int(cache_read_tokens or 0))
        self.cache_creation_tokens += max(0, int(cache_creation_tokens or 0))
        self.turns += 1
        if model:
            self._model = model
        delta = (
            max(0.0, float(cost_usd))
            if cost_usd is not None
            else _estimate_cost(
                input_toks,
                output_toks,
                model or self._model,
                cache_read_tokens=cache_read_tokens,
                cache_creation_tokens=cache_creation_tokens,
            )
        )
        self.total_cost_usd += delta
        return delta

    def record_tool_call(self) -> None:
        """Increment tool call counter."""
        self.tool_calls += 1

    def summary(self) -> CostSummary:
        elapsed = time.monotonic() - self._start_time
        avg = self.total_cost_usd / self.turns if self.turns > 0 else 0.0
        return CostSummary(
            total_input_tokens=self.input_tokens,
            total_output_tokens=self.output_tokens,
            total_cache_read_tokens=self.cache_read_tokens,
            total_cache_creation_tokens=self.cache_creation_tokens,
            total_cost_usd=self.total_cost_usd,
            turns=self.turns,
            tool_calls=self.tool_calls,
            elapsed_s=elapsed,
            avg_cost_per_turn=avg,
        )

    def format_oneline(self) -> str:
        """One-line summary for toolbar display."""
        total_toks = self.input_tokens + self.output_tokens
        if total_toks == 0:
            return "0 tokens"
        return f"{total_toks:,} tokens | ${self.total_cost_usd:.4f}"

    def format_summary(self) -> str:
        """Multi-line summary for /cost command."""
        s = self.summary()
        elapsed_min = s.elapsed_s / 60
        lines = [
            f"Session Cost Summary ({elapsed_min:.1f} min)",
            f"  Input tokens:  {s.total_input_tokens:>10,}",
            f"  Output tokens: {s.total_output_tokens:>10,}",
            f"  Total tokens:  {s.total_input_tokens + s.total_output_tokens:>10,}",
            f"  Cache read:    {s.total_cache_read_tokens:>10,}",
            f"  Cache write:   {s.total_cache_creation_tokens:>10,}",
            f"  Turns:         {s.turns:>10}",
            f"  Tool calls:    {s.tool_calls:>10}",
            f"  Total cost:    ${s.total_cost_usd:>9.4f}",
            f"  Avg/turn:      ${s.avg_cost_per_turn:>9.4f}",
        ]
        if self._model:
            lines.insert(1, f"  Model:         {self._model}")
        return "\n".join(lines)


def _estimate_cost(
    input_toks: int,
    output_toks: int,
    model: str,
    *,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
) -> float:
    """Estimate cost in USD for given token counts and model name."""
    return estimate_cost_usd(
        model,
        input_tokens=max(0, int(input_toks or 0)),
        output_tokens=max(0, int(output_toks or 0)),
        cache_read_tokens=max(0, int(cache_read_tokens or 0)),
        cache_write_tokens=max(0, int(cache_creation_tokens or 0)),
    )
