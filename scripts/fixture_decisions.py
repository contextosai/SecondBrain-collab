#!/usr/bin/env python3
"""Regenerate the AutoData "decisions" autotune fixture deterministically.

Default corpus is a bundled mini-set of 9 synthetic decision notes in
``brain/autotune/fixtures/sample_decisions/`` so a fresh clone can run
this script with no setup. Point ``--corpus-glob`` at your own vault
(e.g. ``"vault/03_decisions/*.md"``) once you have one.

Pipeline:

  1. Discover markdown via ``--corpus-glob`` and emit a fixture YAML via
     :func:`brain.autodata.fixture_init.scaffold_fixture_from_vault`.
  2. Patch three deliberately-borderline sources (one per AutoData
     gradient axis) so the autotune lane has three independent ±0.05
     mutations to discover.
  3. Optionally probe the lane evaluator at baseline + each unlocking
     mutation so you can verify the gradient lands as designed.

Usage:

    .venv/bin/python scripts/fixture_decisions.py
    .venv/bin/python scripts/fixture_decisions.py --probe
    .venv/bin/python scripts/fixture_decisions.py \\
        --corpus-glob "vault/03_decisions/*.md" --probe

The fixture itself stays out of git — it embeds private vault content
when pointed at a real vault, and produces noisy diffs from text
truncation. This script is the durable artifact instead.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from brain.autodata.contracts import AutoDataConfig  # noqa: E402
from brain.autodata.fixture_init import scaffold_fixture_from_vault  # noqa: E402
from brain.autodata.tuning import config_to_autodata_tuning  # noqa: E402


# ──────────────────────────────────────────────────────────────────────────────
# Defaults
#
# DEFAULT_CORPUS points at the bundled synthetic samples so a fresh clone
# can run the script with no extra setup. Override with --corpus-glob.
DEFAULT_CORPUS = "brain/autotune/fixtures/sample_decisions/*.md"

# Borderline assignments — one source per gradient axis. Keys are exact
# source IDs as emitted by fixture_init's slug function (filename stem,
# lowercased, non-alphanumerics → '-'). Each pair is positioned to fail
# exactly one paper-default acceptance gate by 0.05:
#
#   • H1 (weak too high):  weak=0.70 fails  weak_avg_max=0.65;
#                          unlocked by  weak_avg_max → 0.70
#   • H2 (strong too low): strong=0.58 fails strong_avg_min=0.60;
#                          unlocked by  strong_avg_min → 0.55
#   • H3 (gap too small):  gap=0.15  fails  gap_min=0.20;
#                          unlocked by  gap_min       → 0.15
#
# Bundled-sample IDs are stable; if you point --corpus-glob at your own
# vault, edit the dict to map your real source IDs to the same axes
# (the script logs anything in this dict that didn't match the corpus).
BORDERLINE: dict[str, tuple[str, float, float]] = {
    "decision-h1-pricing-strategy":     ("H1", 0.70, 0.92),
    "decision-h2-incident-postmortem":  ("H2", 0.30, 0.58),
    "decision-h3-database-migration":   ("H3", 0.50, 0.65),
}

OUTPUT_PATH = REPO / "state" / "autodata" / "fixtures" / "autodata.decisions.yaml"


# ──────────────────────────────────────────────────────────────────────────────
# Build


def build(*, corpus_glob: str, output: Path) -> tuple[Path, list, int]:
    written, sources = scaffold_fixture_from_vault(
        globs=[corpus_glob],
        output=output,
        name="autodata.decisions",
        root=REPO,
        weak_score=0.40,
        strong_score=0.85,
    )
    data = yaml.safe_load(written.read_text(encoding="utf-8"))
    patched = 0
    for src in data["sources"]:
        sid = src["id"]
        if sid in BORDERLINE:
            label, w, s = BORDERLINE[sid]
            src["responses"]["weak_score"] = w
            src["responses"]["strong_score"] = s
            if not src["title"].startswith("["):
                src["title"] = f"[{label}] " + src["title"]
            patched += 1
    written.write_text(
        yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8"
    )
    return written, sources, patched


# ──────────────────────────────────────────────────────────────────────────────
# Optional gradient probe


def probe(fixture_path: Path) -> None:
    from brain.autotune.evaluators import AutoDataEvaluator
    from brain.autotune.registry import LaneRegistry

    spec = LaneRegistry().get("autodata")
    evaluator = AutoDataEvaluator()
    trials = {
        "baseline":             {},
        "weak_avg_max +0.05":   {"weak_avg_max": 0.70},
        "strong_avg_min -0.05": {"strong_avg_min": 0.55},
        "gap_min -0.05":        {"gap_min": 0.15},
    }
    print(f"\n{'trial':24s}  {'primary':>8s}  unlocked")
    print("-" * 80)
    baseline_accepted: set[str] = set()
    for name, accept_overrides in trials.items():
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            for f in [
                "brain/autotune/specs/autodata.yaml",
                "brain/autotune/fixtures/autodata.smoke.yaml",
                "brain/autotune/fixtures/autodata.core.yaml",
            ]:
                (ws / f).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(REPO / f, ws / f)
            tuning = config_to_autodata_tuning(AutoDataConfig())
            tuning["acceptance"].update(accept_overrides)
            tuning_target = ws / spec.mutable_paths[0]
            tuning_target.parent.mkdir(parents=True, exist_ok=True)
            tuning_target.write_text(
                yaml.safe_dump(tuning, sort_keys=False), encoding="utf-8"
            )
            result = evaluator.evaluate(
                spec=spec, workspace_root=ws, run_id=f"probe-{name}",
                pack=str(fixture_path),
            )
            accepted_ids = {d.case_id for d in result.case_details if d.score == 1.0}
            if name == "baseline":
                baseline_accepted = accepted_ids
                unlocked = ""
            else:
                diff = sorted(accepted_ids - baseline_accepted)
                unlocked = ", ".join(d[:50] + "…" for d in diff) or "(no change)"
            print(f"{name:24s}  {result.primary_metric_value:>8.3f}  {unlocked}")


# ──────────────────────────────────────────────────────────────────────────────
# Entrypoint


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    parser.add_argument(
        "--corpus-glob",
        type=str,
        default=DEFAULT_CORPUS,
        help=(
            "Glob (relative to repo root) for source markdown. "
            f"Default: bundled synthetic corpus at {DEFAULT_CORPUS!r}. "
            "Override with e.g. 'vault/03_decisions/*.md' to use your own vault."
        ),
    )
    parser.add_argument(
        "--out", type=Path, default=OUTPUT_PATH,
        help=f"Output fixture path (default: {OUTPUT_PATH.relative_to(REPO)})",
    )
    parser.add_argument(
        "--probe", action="store_true",
        help="Also run the gradient probe (baseline + 3 unlocking mutations).",
    )
    args = parser.parse_args()

    written, sources, patched = build(
        corpus_glob=args.corpus_glob, output=args.out
    )
    if not sources:
        print(
            f"No markdown matched glob {args.corpus_glob!r} under {REPO}. "
            "Check the path or pass --corpus-glob.",
            file=sys.stderr,
        )
        return 1

    print(f"Wrote {written}")
    print(f"  corpus glob:               {args.corpus_glob}")
    print(f"  sources scaffolded:        {len(sources)}")
    print(f"  borderline patches applied: {patched}/{len(BORDERLINE)}")
    missing = set(BORDERLINE) - {s.id for s in sources}
    if missing:
        print("  MISSING from corpus (patch skipped):")
        for sid in sorted(missing):
            print(f"    - {sid}")
    if args.probe:
        probe(written)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
