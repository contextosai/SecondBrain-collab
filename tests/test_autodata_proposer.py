"""Tests for the propose-validate flow.

Meta-optimizer proposes; autotune lane judges. All offline via the
deterministic stub provider already used elsewhere in the AutoData stack.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from brain.autodata.contracts import AutoDataConfig
from brain.autodata.meta import HarnessVariant
from brain.autodata.proposer import (
    apply_variant,
    propose_with_meta_optimizer,
    render_diff,
    validate_with_lane,
)
from brain.autodata.tuning import (
    PROMPT_PATCH_TEXT,
    config_to_autodata_tuning,
    write_autodata_tuning,
)

pytestmark = [pytest.mark.integration]


REPO = Path(__file__).resolve().parent.parent
CORE_FIXTURE = REPO / "brain" / "autotune" / "fixtures" / "autodata.core.yaml"


# ──────────────────────────────────────────────────────────────────────────────
# Workspace helper — mirror just what the lane evaluator reads.


def _mirror_repo(repo: Path, target: Path, *, tuning: dict) -> None:
    """Copy the bare-minimum repo files for AutoDataEvaluator + spec lookup."""
    needed = [
        "brain/autotune/fixtures/autodata.core.yaml",
        "brain/autotune/fixtures/autodata.smoke.yaml",
        "brain/autotune/specs/autodata.yaml",
    ]
    for rel in needed:
        src = repo / rel
        if not src.exists():
            continue
        dst = target / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    tuning_path = target / "brain" / "autodata" / "tuning.yaml"
    tuning_path.parent.mkdir(parents=True, exist_ok=True)
    write_autodata_tuning(tuning, path=tuning_path)


# ──────────────────────────────────────────────────────────────────────────────
# Propose


def test_propose_finds_perfect_score_on_core_pack():
    proposal = propose_with_meta_optimizer(
        fixture_path=CORE_FIXTURE, iterations=30, seed=0
    )
    assert proposal.best.score == pytest.approx(1.0)
    assert proposal.iterations == 30
    accept = proposal.best.tuning.get("acceptance") or {}
    # The three known gradient axes must be relaxed past their paper defaults.
    assert accept.get("weak_avg_max") == pytest.approx(0.70)
    assert accept.get("strong_avg_min") == pytest.approx(0.55)
    assert accept.get("gap_min") == pytest.approx(0.15)


def test_propose_history_records_action_breakdown():
    proposal = propose_with_meta_optimizer(
        fixture_path=CORE_FIXTURE, iterations=10, seed=1
    )
    evals = [h for h in proposal.history if h.get("action") == "evaluate"]
    init = [h for h in proposal.history if h.get("action") == "init"]
    assert len(init) == 1
    assert len(evals) == 10
    assert proposal.accepted_count + proposal.rejected_count == len(evals)


def test_propose_seed_reproducibility():
    a = propose_with_meta_optimizer(fixture_path=CORE_FIXTURE, iterations=20, seed=42)
    b = propose_with_meta_optimizer(fixture_path=CORE_FIXTURE, iterations=20, seed=42)
    assert a.best.tuning == b.best.tuning
    assert a.history == b.history


# ──────────────────────────────────────────────────────────────────────────────
# Validate


def test_validate_accepts_real_improvement(tmp_path: Path):
    paper_defaults = config_to_autodata_tuning(AutoDataConfig())
    workspace = tmp_path / "ws"
    _mirror_repo(REPO, workspace, tuning=paper_defaults)

    converged = config_to_autodata_tuning(AutoDataConfig())
    converged["acceptance"]["weak_avg_max"] = 0.70
    converged["acceptance"]["strong_avg_min"] = 0.55
    converged["acceptance"]["gap_min"] = 0.15
    variant = HarnessVariant.from_tuning(converged, variant_id="probe")

    verdict = validate_with_lane(variant=variant, repo_root=workspace, pack="core")
    assert verdict.accepted is True
    assert verdict.baseline.primary_metric_value == pytest.approx(0.571429)
    assert verdict.candidate.primary_metric_value == pytest.approx(1.0)
    assert verdict.decision.raw_primary_gain > 0.4


def test_validate_rejects_no_op_proposal(tmp_path: Path):
    """When the proposal equals the baseline, gain is 0 and the metric judge fails."""

    paper_defaults = config_to_autodata_tuning(AutoDataConfig())
    workspace = tmp_path / "ws"
    _mirror_repo(REPO, workspace, tuning=paper_defaults)

    variant = HarnessVariant.from_tuning(paper_defaults, variant_id="probe-noop")
    verdict = validate_with_lane(variant=variant, repo_root=workspace, pack="core")
    assert verdict.accepted is False
    assert verdict.decision.raw_primary_gain == pytest.approx(0.0)


def test_validate_rejects_harmful_proposal(tmp_path: Path):
    """A proposal that tightens thresholds below paper defaults should regress."""

    converged = config_to_autodata_tuning(AutoDataConfig())
    converged["acceptance"]["weak_avg_max"] = 0.70
    converged["acceptance"]["strong_avg_min"] = 0.55
    converged["acceptance"]["gap_min"] = 0.15
    workspace = tmp_path / "ws"
    _mirror_repo(REPO, workspace, tuning=converged)

    bad = config_to_autodata_tuning(AutoDataConfig())
    bad["acceptance"]["gap_min"] = 0.50  # absurdly tight
    variant = HarnessVariant.from_tuning(bad, variant_id="probe-bad")
    verdict = validate_with_lane(variant=variant, repo_root=workspace, pack="core")
    assert verdict.accepted is False
    # candidate must be worse than baseline
    assert verdict.candidate.primary_metric_value < verdict.baseline.primary_metric_value


# ──────────────────────────────────────────────────────────────────────────────
# Apply


def test_apply_variant_writes_canonical_tuning(tmp_path: Path):
    workspace = tmp_path / "ws"
    paper = config_to_autodata_tuning(AutoDataConfig())
    _mirror_repo(REPO, workspace, tuning=paper)

    converged = dict(paper)
    converged["acceptance"] = {**paper["acceptance"], "gap_min": 0.15}
    variant = HarnessVariant.from_tuning(converged, variant_id="apply")

    from brain.autotune.registry import LaneRegistry

    spec = LaneRegistry().get("autodata")
    target = apply_variant(variant=variant, repo_root=workspace, spec=spec)
    text = target.read_text(encoding="utf-8")
    parsed = yaml.safe_load(text)
    assert parsed["acceptance"]["gap_min"] == pytest.approx(0.15)
    # Prompt-patch keys preserved with all toggles defined.
    for key in PROMPT_PATCH_TEXT:
        assert key in parsed["prompt_patches"]


# ──────────────────────────────────────────────────────────────────────────────
# Diff helper


def test_render_diff_shows_changed_lines():
    base = "a\nb\nc\n"
    cand = "a\nB\nc\nd\n"
    out = render_diff(baseline_text=base, candidate_text=cand)
    assert "- b" in out
    assert "+ B" in out
    assert "+ d" in out


# ──────────────────────────────────────────────────────────────────────────────
# CLI smoke


def test_cli_propose_validate_help_runs():
    from typer.testing import CliRunner
    from brain.cli import app

    runner = CliRunner()
    result = runner.invoke(app, ["autodata", "propose-validate", "--help"])
    assert result.exit_code == 0, result.output
    assert "Meta-optimizer proposes" in result.output
    assert "--apply" in result.output
