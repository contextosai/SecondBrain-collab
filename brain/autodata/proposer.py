"""Propose-and-validate bridge: meta-optimizer searches, autotune lane judges.

Pattern:

  1. Run :class:`MetaOptimizer` in-process against the autotune fixture (fast,
     stochastic, no governance).
  2. Take the best variant it discovered.
  3. Apply that variant's tuning to a *mirrored* workspace and run the same
     :class:`AutoDataEvaluator` the autotune ``autodata`` lane uses to score
     baseline and candidate.
  4. Hand both EvaluationResults to ``brain.autotune.ensemble.evaluate_ensemble``
     — same metric judge, contract judge, regression judge, pairwise judge
     and complexity tax the lane applies.
  5. Return the verdict; the caller decides whether to commit.

This gives meta-opt's speed (~0.03s for 30 iterations) AND the lane's full
governance (judge ensemble, complexity tax, regression detection) without
making the lane retry the search.
"""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory


from brain.autotune.ensemble import evaluate_ensemble
from brain.autotune.evaluators.autodata import AutoDataEvaluator
from brain.autotune.registry import LaneRegistry
from brain.autotune.schemas import AcceptanceDecision, EnsembleResult, EvaluationResult, LaneSpec

from .contracts import AutoDataConfig
from .fixtures import StubProvider, load_fixture, make_fixture_router
from .loop import AutoDataLoop
from .meta import HarnessVariant, MetaOptimizer, make_validation_evaluator
from .tuning import write_autodata_tuning

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────────────
# Propose


@dataclass
class ProposalResult:
    """The meta-optimizer's output, ready to hand to the lane validator."""

    best: HarnessVariant
    iterations: int
    accepted_count: int
    rejected_count: int
    history: list[dict]


def propose_with_meta_optimizer(
    *,
    fixture_path: Path,
    iterations: int = 30,
    seed: int = 0,
    temperature: float = 0.1,
    max_rounds: int = 4,
) -> ProposalResult:
    """Run the meta-optimizer headlessly against an autotune fixture pack.

    Returns the best :class:`HarnessVariant` and the run history. No disk
    writes; safe to call repeatedly.
    """

    fixture = load_fixture(fixture_path)
    provider = StubProvider(make_fixture_router(fixture))
    sources = [(s.id, s.title, s.text) for s in fixture.sources]

    def _loop_factory(variant: HarnessVariant) -> AutoDataLoop:
        return AutoDataLoop.from_tuning(
            tuning=variant.tuning,
            challenger=provider,
            qv=provider,
            weak=provider,
            strong=provider,
            judge=provider,
            base_config=AutoDataConfig(max_rounds=max_rounds),
        )

    evaluator = make_validation_evaluator(
        loop_factory=_loop_factory, validation_sources=sources
    )
    opt = MetaOptimizer(
        base_config=AutoDataConfig(max_rounds=max_rounds),
        evaluator=evaluator,
        temperature=temperature,
        seed=seed,
    )
    best = opt.run(iterations=iterations)
    accepted = sum(
        1 for h in opt.history if h.get("action") == "evaluate" and h.get("accepted")
    )
    rejected = sum(
        1 for h in opt.history if h.get("action") == "evaluate" and not h.get("accepted")
    )
    return ProposalResult(
        best=best,
        iterations=iterations,
        accepted_count=accepted,
        rejected_count=rejected,
        history=opt.history,
    )


# ──────────────────────────────────────────────────────────────────────────────
# Validate


@dataclass
class ValidationVerdict:
    """Result of running a proposed variant through the autotune lane judges."""

    accepted: bool
    decision: AcceptanceDecision
    ensemble: EnsembleResult
    baseline: EvaluationResult
    candidate: EvaluationResult
    spec: LaneSpec


def validate_with_lane(
    *,
    variant: HarnessVariant,
    repo_root: Path,
    pack: str = "core",
    lane_name: str = "autodata",
) -> ValidationVerdict:
    """Score baseline + candidate with the autotune evaluator, then judge.

    The candidate is applied to a *mirrored* workspace under tmp; the real
    repo is never modified by this call. Use the returned verdict's
    ``accepted`` flag to decide whether to apply the change to the real
    workspace.
    """

    spec = LaneRegistry().get(lane_name)
    evaluator = AutoDataEvaluator()

    # 1. Score baseline (real repo, unchanged).
    baseline_result = evaluator.evaluate(
        spec=spec, workspace_root=repo_root, run_id="proposer-baseline", pack=pack
    )

    # 2. Mirror just the files the evaluator touches into a tmpdir, apply
    #    the proposed tuning, and score the candidate.
    with TemporaryDirectory(prefix="sb-autodata-validate-") as tmp:
        ws = Path(tmp)
        _mirror_minimum(repo_root=repo_root, target=ws, spec=spec, pack=pack)
        write_autodata_tuning(
            variant.tuning, path=ws / spec.mutable_paths[0]
        )
        candidate_result = evaluator.evaluate(
            spec=spec, workspace_root=ws, run_id="proposer-candidate", pack=pack
        )

        # Diff between baseline and candidate tuning files (lines added).
        baseline_text = (repo_root / spec.mutable_paths[0]).read_text(encoding="utf-8")
        candidate_text = (ws / spec.mutable_paths[0]).read_text(encoding="utf-8")
        lines_added = max(
            len(candidate_text.splitlines()) - len(baseline_text.splitlines()), 0
        )

    # 3. Hand to the same ensemble the lane uses.
    ensemble, _metrics = evaluate_ensemble(
        spec=spec,
        baseline=baseline_result,
        candidate=candidate_result,
        files_touched=[spec.mutable_paths[0]],
        lines_added=lines_added,
        paths_allowed=True,
    )

    # The metric judge's full decision is in its details payload.
    metric_judge = next((j for j in ensemble.judges if j.judge == "metric"), None)
    decision = AcceptanceDecision.model_validate(
        metric_judge.details if metric_judge else {}
    ) if metric_judge else AcceptanceDecision(accepted=False, reasons=["no metric judge"])

    return ValidationVerdict(
        accepted=ensemble.accepted,
        decision=decision,
        ensemble=ensemble,
        baseline=baseline_result,
        candidate=candidate_result,
        spec=spec,
    )


def apply_variant(
    *,
    variant: HarnessVariant,
    repo_root: Path,
    spec: LaneSpec,
) -> Path:
    """Write the variant's tuning to the real repo. Returns the file path."""

    target = repo_root / spec.mutable_paths[0]
    write_autodata_tuning(variant.tuning, path=target)
    return target


# ──────────────────────────────────────────────────────────────────────────────
# Helpers


def _mirror_minimum(
    *,
    repo_root: Path,
    target: Path,
    spec: LaneSpec,
    pack: str,
) -> None:
    """Copy the bare minimum the AutoData evaluator needs into a temp workspace.

    The evaluator reads:
      • spec.mutable_paths[0]   (we'll overwrite this with the candidate)
      • brain/autotune/fixtures/autodata.<pack>.yaml
      • brain/autotune/fixtures/autodata.yaml (default fallback)
    """

    files: list[str] = list(spec.mutable_paths)
    fixtures_dir = "brain/autotune/fixtures"
    files += [
        f"{fixtures_dir}/autodata.{pack}.yaml",
        f"{fixtures_dir}/autodata.yaml",
    ]
    for rel in files:
        src = repo_root / rel
        if not src.exists():
            continue
        dst = target / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def render_diff(
    *,
    baseline_text: str,
    candidate_text: str,
) -> str:
    """Tiny line-level diff for printing. Reusable from the CLI."""

    base_lines = baseline_text.splitlines()
    cand_lines = candidate_text.splitlines()
    out: list[str] = []
    for line in base_lines:
        if line not in cand_lines:
            out.append(f"- {line}")
    for line in cand_lines:
        if line not in base_lines:
            out.append(f"+ {line}")
    return "\n".join(out)


__all__ = [
    "ProposalResult",
    "ValidationVerdict",
    "apply_variant",
    "propose_with_meta_optimizer",
    "render_diff",
    "validate_with_lane",
]
