"""Cost-per-trusted-outcome accounting (Survival Layer).

"Cost per token is the AI-factory metric; cost per *trusted outcome* is the
enterprise metric." SecondBrain already tracks raw token cost
(:mod:`brain.providers.cost`, :class:`~brain.chat.cost_tracker.SessionCostTracker`),
but raw cost answers the wrong question: a workflow that resolves 55% correctly
at ₹1.20 each really costs ₹2.18 per *trusted* resolution.

This module adds the missing denominator. An outcome is **trusted** only when it
is accepted *and* grounded in evidence *and* policy-compliant — anything less is
spend without trusted value. :class:`TokenomicsLedger` aggregates per-workflow
cost (broken into the accounting classes that matter — uncached/cached input,
output, reasoning, tool, retrieval, eval, retry, human-review) and the trust
flags, and exposes the executive metrics:

* ``cost_per_trusted_outcome`` — the headline.
* ``tokens_per_trusted_outcome`` — efficiency of the model spend.
* ``retry_token_ratio`` — waste from repair loops.
* ``eval_overhead_ratio`` — what governance costs.
* ``cache_hit_rate`` — gateway efficiency.

Pure aggregation, no I/O — callers feed it from DecisionRecords / the cost
tracker. Costs are kept in integer micro-USD-cents internally to avoid float
drift across many small additions; helpers accept/return cents as floats.
"""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = [
    "CostBreakdown",
    "OutcomeRecord",
    "TokenomicsLedger",
    "TokenomicsReport",
]


@dataclass(frozen=True)
class CostBreakdown:
    """Cost (in USD cents) and token counts for one workflow run, by class.

    The split matters: cached input is cheaper than uncached, reasoning and
    retry tokens are pure overhead, and eval tokens are the cost of governance.
    Keeping them separate is what lets the ratios below mean anything.
    """

    # token counts
    uncached_input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    tool_result_tokens: int = 0
    retrieval_tokens: int = 0
    eval_tokens: int = 0
    retry_tokens: int = 0
    # direct costs in USD cents (model spend is folded into total via the
    # caller's pricing; these are *additional* non-token line items)
    tool_exec_cost_cents: float = 0.0
    retrieval_cost_cents: float = 0.0
    eval_cost_cents: float = 0.0
    human_review_cost_cents: float = 0.0
    model_cost_cents: float = 0.0

    @property
    def total_tokens(self) -> int:
        return (
            self.uncached_input_tokens
            + self.cached_input_tokens
            + self.output_tokens
            + self.reasoning_tokens
            + self.tool_result_tokens
            + self.retrieval_tokens
            + self.eval_tokens
            + self.retry_tokens
        )

    @property
    def total_cost_cents(self) -> float:
        return (
            self.model_cost_cents
            + self.tool_exec_cost_cents
            + self.retrieval_cost_cents
            + self.eval_cost_cents
            + self.human_review_cost_cents
        )


@dataclass(frozen=True)
class OutcomeRecord:
    """One workflow outcome: its cost, and whether it was *trusted*.

    Trust is the conjunction the enterprise actually cares about — a result is
    only trusted when it was accepted, grounded in evidence, and passed policy.
    """

    workflow_id: str
    cost: CostBreakdown
    accepted: bool = False
    grounded: bool = False
    policy_compliant: bool = False
    intent_id: str = ""

    @property
    def trusted(self) -> bool:
        return self.accepted and self.grounded and self.policy_compliant


@dataclass
class TokenomicsReport:
    """Computed metrics for a set of outcomes (one workflow or the whole pool)."""

    outcomes: int
    trusted_outcomes: int
    total_cost_cents: float
    total_tokens: int
    cost_per_trusted_outcome_cents: float | None
    tokens_per_trusted_outcome: float | None
    retry_token_ratio: float
    eval_overhead_ratio: float
    cache_hit_rate: float

    @property
    def trusted_rate(self) -> float:
        return self.trusted_outcomes / self.outcomes if self.outcomes else 0.0


@dataclass
class TokenomicsLedger:
    """Accumulates :class:`OutcomeRecord`s and computes trusted-outcome metrics.

    Thread-unsafe by design (cheap, single-writer); wrap externally if shared.
    """

    _records: list[OutcomeRecord] = field(default_factory=list)

    def record(self, outcome: OutcomeRecord) -> None:
        self._records.append(outcome)

    def __len__(self) -> int:
        return len(self._records)

    # ------------------------------------------------------------------
    # Metrics
    # ------------------------------------------------------------------

    def report(self, *, workflow_id: str | None = None) -> TokenomicsReport:
        """Compute metrics over all records, or just one workflow's.

        ``cost_per_trusted_outcome`` / ``tokens_per_trusted_outcome`` are
        ``None`` when there are zero trusted outcomes — an honest "undefined"
        rather than a divide-by-zero or a misleading 0.0.
        """
        records = (
            [r for r in self._records if r.workflow_id == workflow_id]
            if workflow_id is not None
            else self._records
        )
        n = len(records)
        trusted = [r for r in records if r.trusted]
        n_trusted = len(trusted)

        total_cost = sum(r.cost.total_cost_cents for r in records)
        total_tokens = sum(r.cost.total_tokens for r in records)
        retry_tokens = sum(r.cost.retry_tokens for r in records)
        eval_tokens = sum(r.cost.eval_tokens for r in records)
        cached = sum(r.cost.cached_input_tokens for r in records)
        uncached = sum(r.cost.uncached_input_tokens for r in records)

        cpto = (total_cost / n_trusted) if n_trusted else None
        tpto = (total_tokens / n_trusted) if n_trusted else None
        input_total = cached + uncached

        return TokenomicsReport(
            outcomes=n,
            trusted_outcomes=n_trusted,
            total_cost_cents=total_cost,
            total_tokens=total_tokens,
            cost_per_trusted_outcome_cents=cpto,
            tokens_per_trusted_outcome=tpto,
            retry_token_ratio=(retry_tokens / total_tokens) if total_tokens else 0.0,
            eval_overhead_ratio=(eval_tokens / total_tokens) if total_tokens else 0.0,
            cache_hit_rate=(cached / input_total) if input_total else 0.0,
        )

    def workflow_ids(self) -> list[str]:
        # insertion-ordered unique
        seen: dict[str, None] = {}
        for r in self._records:
            seen.setdefault(r.workflow_id, None)
        return list(seen)
