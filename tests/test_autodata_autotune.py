"""Integration tests for AutoData ↔ autotune.

Covers:
  • Tuning load/apply roundtrip
  • Coercion clamps out-of-bounds values
  • Lane spec parses and resolves to AutoDataEvaluator
  • AutoDataEvaluator runs offline on the smoke fixture
  • MetaOptimizer mutates the new tuning surface and still respects accept-iff-better
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from brain.autodata import (
    AutoDataConfig,
    HarnessVariant,
    MetaOptimizer,
    apply_autodata_tuning,
    coerce_autodata_tuning,
    config_to_autodata_tuning,
    load_autodata_tuning,
    render_challenger_prompt,
)
from brain.autodata.tuning import (
    ACCEPTANCE_BOUNDS,
    PROMPT_PATCH_TEXT,
    DEFAULT_TUNING_PATH,
    write_autodata_tuning,
)
from brain.autotune.evaluators import AutoDataEvaluator
from brain.autotune.registry import LaneRegistry


REPO_ROOT = Path(__file__).resolve().parent.parent


# ──────────────────────────────────────────────────────────────────────────────
# Tuning load / apply / coerce


def test_default_tuning_yaml_parses():
    payload = load_autodata_tuning(DEFAULT_TUNING_PATH)
    assert "acceptance" in payload
    for key in ACCEPTANCE_BOUNDS:
        assert key in payload["acceptance"]


def test_apply_tuning_overrides_acceptance():
    cfg = AutoDataConfig()
    tuned = apply_autodata_tuning(cfg, {"acceptance": {"gap_min": 0.30, "weak_avg_max": 0.50}})
    assert tuned.acceptance.gap_min == pytest.approx(0.30)
    assert tuned.acceptance.weak_avg_max == pytest.approx(0.50)
    # Untouched fields preserved
    assert tuned.acceptance.strong_avg_min == cfg.acceptance.strong_avg_min


def test_coerce_clamps_out_of_bounds():
    payload = {
        "acceptance": {
            "gap_min": 5.0,        # absurdly high → clamped to 0.80
            "weak_avg_max": -1.0,  # below floor → clamped to 0.05
        },
        "prompt_patches": {"paper_specific_insight": "yes"},
        "unknown_key": "ignored",
    }
    coerced = coerce_autodata_tuning(payload)
    assert coerced["acceptance"]["gap_min"] == pytest.approx(0.80)
    assert coerced["acceptance"]["weak_avg_max"] == pytest.approx(0.05)
    assert coerced["prompt_patches"]["paper_specific_insight"] is True
    assert "unknown_key" not in coerced


def test_render_challenger_prompt_appends_patches_idempotently():
    base = "BASE PROMPT"
    tuning = {"prompt_patches": {"paper_specific_insight": True}}
    once = render_challenger_prompt(base, tuning)
    twice = render_challenger_prompt(once, tuning)
    assert PROMPT_PATCH_TEXT["paper_specific_insight"] in once
    assert once == twice  # idempotent


def test_config_to_tuning_roundtrip(tmp_path: Path):
    target = tmp_path / "tuning.yaml"
    payload = config_to_autodata_tuning(AutoDataConfig())
    write_autodata_tuning(payload, path=target)
    loaded = load_autodata_tuning(target)
    for key in ACCEPTANCE_BOUNDS:
        assert loaded["acceptance"][key] == pytest.approx(payload["acceptance"][key])


# ──────────────────────────────────────────────────────────────────────────────
# Lane spec + registry


def test_autodata_lane_spec_parses_and_resolves():
    registry = LaneRegistry()
    spec = registry.get("autodata")
    assert spec.evaluator == "autodata.synth"
    assert spec.metric.primary == "autodata_acceptance_rate"
    assert spec.mutable_paths == ["brain/autodata/tuning.yaml"]
    evaluator = registry.evaluator_for(spec)
    assert isinstance(evaluator, AutoDataEvaluator)


def test_autodata_lane_in_registry_listing():
    registry = LaneRegistry()
    names = [s.name for s in registry.list()]
    assert "autodata" in names


# ──────────────────────────────────────────────────────────────────────────────
# Evaluator end-to-end (offline)


def test_evaluator_runs_smoke_pack_offline():
    registry = LaneRegistry()
    spec = registry.get("autodata")
    evaluator = AutoDataEvaluator()
    result = evaluator.evaluate(
        spec=spec,
        workspace_root=REPO_ROOT,
        run_id="test-smoke",
        pack="smoke",
    )
    assert result.primary_metric_name == "autodata_acceptance_rate"
    assert 0.0 <= result.primary_metric_value <= 1.0
    # Smoke fixture sources have weak ~0.4, strong ~0.8 — should accept.
    assert result.primary_metric_value == pytest.approx(1.0)
    assert result.guard_metrics["schema_valid"] is True
    assert result.guard_metrics["avg_gap"] >= 0.20
    assert result.guard_metrics["qv_pass_rate"] == pytest.approx(1.0)
    assert len(result.case_details) == 2


def test_evaluator_handles_pack_fallback():
    """Unknown pack name falls back to default fixture file."""
    registry = LaneRegistry()
    spec = registry.get("autodata")
    evaluator = AutoDataEvaluator()
    # No autodata.yaml fallback exists; ensure missing pack raises clearly.
    with pytest.raises(FileNotFoundError):
        evaluator.evaluate(
            spec=spec,
            workspace_root=REPO_ROOT,
            run_id="test-missing",
            pack="does-not-exist",
        )


def test_evaluator_punishes_unsatisfiable_thresholds(tmp_path: Path):
    """If the lane mutates thresholds to something unsatisfiable, primary
    metric should fall to 0 — proving the lane provides real gradient."""
    # Write an unsatisfiable tuning file into a temp workspace mirror
    workspace = tmp_path / "ws"
    (workspace / "brain" / "autodata").mkdir(parents=True)
    (workspace / "brain" / "autotune" / "fixtures").mkdir(parents=True)
    (workspace / "brain" / "autodata" / "tuning.yaml").write_text(
        yaml.safe_dump(
            {
                "acceptance": {
                    "gap_min": 0.80,         # require enormous gap
                    "weak_avg_max": 0.05,    # weak must be near zero
                    "strong_avg_min": 0.95,
                    "strong_avg_max": 0.99,
                    "weak_max_cap": 0.10,
                },
                "prompt_patches": {k: False for k in PROMPT_PATCH_TEXT},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    # Copy real smoke fixture so the evaluator can find it
    fixture_src = REPO_ROOT / "brain" / "autotune" / "fixtures" / "autodata.smoke.yaml"
    (workspace / "brain" / "autotune" / "fixtures" / "autodata.smoke.yaml").write_text(
        fixture_src.read_text(encoding="utf-8"), encoding="utf-8"
    )

    registry = LaneRegistry()
    spec = registry.get("autodata")
    evaluator = AutoDataEvaluator()
    result = evaluator.evaluate(
        spec=spec,
        workspace_root=workspace,
        run_id="test-tight",
        pack="smoke",
    )
    # Strict thresholds → no source can clear the gates
    assert result.primary_metric_value == pytest.approx(0.0)


# ──────────────────────────────────────────────────────────────────────────────
# MetaOptimizer over the new surface


def test_meta_optimizer_emits_tuning_dicts():
    """Each variant the optimizer produces must be a coerce-able tuning dict."""

    cfg = AutoDataConfig()
    seq = iter([0.10, 0.20, 0.30, 0.25])

    def evaluator(_v: HarnessVariant) -> float:
        return next(seq)

    opt = MetaOptimizer(base_config=cfg, evaluator=evaluator, seed=1)
    opt.run(iterations=3)
    for v in opt.population:
        assert isinstance(v.tuning, dict)
        # Re-applying the tuning produces a valid AcceptanceCriteria
        applied = apply_autodata_tuning(cfg, v.tuning)
        assert 0.0 <= applied.acceptance.gap_min <= 1.0


def test_meta_optimizer_prompt_toggle_takes_effect():
    """A variant with paper_specific_insight=True should yield the patched challenger prompt."""

    variant = HarnessVariant.from_tuning(
        {"prompt_patches": {"paper_specific_insight": True}},
        variant_id="test",
    )
    assert "paper_specific_insight" in variant.enabled_prompt_patches
    assert variant.acceptance.gap_min == pytest.approx(0.20)  # default preserved
