"""AutoData meta-optimizer (outer loop).

Boltzmann-sampling evolutionary optimizer over harness *variants*. A variant
is a frozen snapshot of the AutoData tuning surface — the same surface that
the autotune ``autodata`` lane mutates — so both ``sb autodata meta-optimize``
and ``sb autotune run autodata`` operate over an identical parameter space.

Selection: P(parent) ∝ exp(score / T), default T = 0.1.
Acceptance: mutant accepted iff validation score *strictly* greater than parent.

We deliberately do NOT use a code-editing agent. Mutations are bounded edits
to the tuning dict (threshold perturbation or prompt-patch toggle).
"""

from __future__ import annotations

import logging
import math
import random
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Sequence

from .contracts import AcceptanceCriteria, AutoDataConfig
from .loop import AutoDataLoop
from .tuning import (
    ACCEPTANCE_BOUNDS,
    PROMPT_PATCH_TEXT,
    apply_autodata_tuning,
    coerce_autodata_tuning,
    config_to_autodata_tuning,
)

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────────────
# Variant


@dataclass(frozen=True)
class HarnessVariant:
    """A harness configuration represented as an AutoData tuning dict.

    ``tuning`` is the canonical mutable state — same shape as ``tuning.yaml``,
    same shape that the autotune lane writes. ``score`` is the validation
    pass-rate measured by the evaluator. ``parent_id`` chains lineage.
    """

    variant_id: str
    tuning: dict[str, Any]
    score: float = 0.0
    parent_id: str | None = None
    notes: str = ""

    # ── tuning <-> objects ───────────────────────────────────────────────────

    @classmethod
    def baseline(cls, variant_id: str = "v0") -> "HarnessVariant":
        return cls(
            variant_id=variant_id,
            tuning=config_to_autodata_tuning(AutoDataConfig()),
            notes="baseline (paper defaults)",
        )

    @classmethod
    def from_tuning(
        cls,
        tuning: dict[str, Any],
        *,
        variant_id: str,
        parent_id: str | None = None,
        notes: str = "",
    ) -> "HarnessVariant":
        return cls(
            variant_id=variant_id,
            tuning=coerce_autodata_tuning(tuning),
            parent_id=parent_id,
            notes=notes,
        )

    @property
    def acceptance(self) -> AcceptanceCriteria:
        """Project the tuning dict onto an :class:`AcceptanceCriteria`."""

        cfg = apply_autodata_tuning(AutoDataConfig(), self.tuning)
        return cfg.acceptance

    @property
    def enabled_prompt_patches(self) -> list[str]:
        patches = (self.tuning or {}).get("prompt_patches") or {}
        if not isinstance(patches, dict):
            return []
        return [k for k, v in patches.items() if v and k in PROMPT_PATCH_TEXT]


# ──────────────────────────────────────────────────────────────────────────────
# Boltzmann sampler


def boltzmann_select(
    population: Sequence[HarnessVariant],
    *,
    temperature: float = 0.1,
    rng: random.Random | None = None,
) -> HarnessVariant:
    """Pick a variant with probability ∝ exp(score / T).

    With T=0.1 (the AutoData default) high-scoring variants dominate
    selection but exploration of lower-scoring ones is preserved.
    """

    if not population:
        raise ValueError("population must be non-empty")
    if temperature <= 0:
        raise ValueError("temperature must be > 0")

    rng = rng or random.Random()
    scores = [v.score for v in population]
    smax = max(scores)
    weights = [math.exp((s - smax) / temperature) for s in scores]
    total = sum(weights)
    if total == 0.0:
        return rng.choice(list(population))
    probs = [w / total for w in weights]
    r = rng.random()
    acc = 0.0
    for variant, p in zip(population, probs):
        acc += p
        if r <= acc:
            return variant
    return population[-1]


# ──────────────────────────────────────────────────────────────────────────────
# Mutation menu


def _mutate_thresholds(parent: HarnessVariant, rng: random.Random) -> dict[str, Any]:
    new_tuning = deepcopy(parent.tuning)
    accept = dict(new_tuning.get("acceptance") or {})
    field_name = rng.choice(list(ACCEPTANCE_BOUNDS.keys()))
    delta = rng.choice([-0.05, +0.05])
    current = float(accept.get(field_name) or getattr(AcceptanceCriteria(), field_name))
    new_value = round(current + delta, 4)
    low, high = ACCEPTANCE_BOUNDS[field_name]
    new_value = max(low, min(high, new_value))
    accept[field_name] = new_value
    new_tuning["acceptance"] = accept
    return new_tuning


def _mutate_prompt_patches(parent: HarnessVariant, rng: random.Random) -> dict[str, Any]:
    new_tuning = deepcopy(parent.tuning)
    patches = dict(new_tuning.get("prompt_patches") or {})
    keys = list(PROMPT_PATCH_TEXT.keys())
    target = rng.choice(keys)
    patches[target] = not bool(patches.get(target, False))
    new_tuning["prompt_patches"] = patches
    return new_tuning


# ──────────────────────────────────────────────────────────────────────────────
# Optimizer


@dataclass
class MetaOptimizer:
    """Boltzmann-sampling evolutionary optimizer over AutoData harness variants.

    Usage:

        opt = MetaOptimizer(
            base_config=cfg,
            evaluator=lambda variant: pass_rate_on_validation(variant),
        )
        opt.run(iterations=20)
        best = opt.best_variant()
    """

    base_config: AutoDataConfig
    evaluator: Callable[[HarnessVariant], float]
    """Callable returning a validation score in [0, 1] for a variant."""
    temperature: float = 0.1
    seed: int | None = None
    population: list[HarnessVariant] = field(default_factory=list)
    history: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._rng = random.Random(self.seed)
        if not self.population:
            baseline = HarnessVariant.baseline()
            baseline = replace(baseline, score=self.evaluator(baseline))
            self.population.append(baseline)
            self.history.append(
                {
                    "iteration": 0,
                    "action": "init",
                    "variant_id": baseline.variant_id,
                    "score": baseline.score,
                }
            )

    def run(self, *, iterations: int) -> HarnessVariant:
        """Run ``iterations`` mutate-evaluate-accept rounds. Returns best variant."""

        for it in range(1, iterations + 1):
            parent = boltzmann_select(
                self.population, temperature=self.temperature, rng=self._rng
            )
            mutant = self._mutate(parent, iteration=it)
            mutant_score = self.evaluator(mutant)
            mutant = replace(mutant, score=mutant_score)

            accepted = mutant_score > parent.score
            self.history.append(
                {
                    "iteration": it,
                    "action": "evaluate",
                    "parent_id": parent.variant_id,
                    "parent_score": parent.score,
                    "mutant_id": mutant.variant_id,
                    "mutant_score": mutant_score,
                    "accepted": accepted,
                    "notes": mutant.notes,
                }
            )
            if accepted:
                self.population.append(mutant)
        return self.best_variant()

    def best_variant(self) -> HarnessVariant:
        return max(self.population, key=lambda v: v.score)

    def _mutate(self, parent: HarnessVariant, *, iteration: int) -> HarnessVariant:
        kind = self._rng.choice(["threshold", "prompt"])
        if kind == "threshold":
            new_tuning = _mutate_thresholds(parent, self._rng)
            notes = "threshold-perturbation"
        else:
            new_tuning = _mutate_prompt_patches(parent, self._rng)
            notes = "prompt-patch-toggle"
        return HarnessVariant.from_tuning(
            new_tuning,
            variant_id=f"v{iteration}",
            parent_id=parent.variant_id,
            notes=notes,
        )


# ──────────────────────────────────────────────────────────────────────────────
# Validation evaluator helper


def make_validation_evaluator(
    *,
    loop_factory: Callable[[HarnessVariant], AutoDataLoop],
    validation_sources: Sequence[tuple[str, str, str]],
) -> Callable[[HarnessVariant], float]:
    """Return an evaluator that runs ``loop_factory(variant)`` over the validation set.

    ``validation_sources`` is a sequence of ``(source_id, title, text)``
    triples. Score is the fraction of sources that produced an accepted
    item — the AutoData "validation pass rate".
    """

    sources = list(validation_sources)

    def _evaluate(variant: HarnessVariant) -> float:
        if not sources:
            return 0.0
        loop = loop_factory(variant)
        accepted = 0
        for source_id, title, text in sources:
            r = loop.generate_for_source(
                source_text=text, source_id=source_id, title=title
            )
            if r.accepted:
                accepted += 1
        return accepted / len(sources)

    return _evaluate


__all__ = [
    "HarnessVariant",
    "MetaOptimizer",
    "boltzmann_select",
    "make_validation_evaluator",
]
