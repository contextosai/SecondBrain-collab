"""CLI commands for the AutoData subsystem.

Exposed as ``sb autodata generate``, ``sb autodata meta-optimize``,
``sb autodata propose-validate``, and ``sb autodata status``. Wired into
``brain/cli/__init__.py``.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional

import typer

from brain.config import get_settings

logger = logging.getLogger(__name__)


def register(app: typer.Typer) -> None:
    """Register AutoData commands on a Typer app."""

    @app.command("generate")
    def generate(
        sources: list[Path] = typer.Argument(
            ..., help="One or more source files (markdown / text) to ground on."
        ),
        out: Optional[Path] = typer.Option(
            None,
            "--out",
            help="Output dir (default: state/autodata/<timestamp>).",
        ),
        max_rounds: int = typer.Option(
            8, "--max-rounds", help="Inner-loop rounds per source."
        ),
        weak_provider: Optional[str] = typer.Option(
            None, "--weak-provider", help="Provider for weak solver."
        ),
        weak_model: Optional[str] = typer.Option(None, "--weak-model"),
        strong_provider: Optional[str] = typer.Option(
            None, "--strong-provider", help="Provider for strong solver."
        ),
        strong_model: Optional[str] = typer.Option(None, "--strong-model"),
        challenger_provider: Optional[str] = typer.Option(None, "--challenger-provider"),
        challenger_model: Optional[str] = typer.Option(None, "--challenger-model"),
        judge_provider: Optional[str] = typer.Option(None, "--judge-provider"),
        judge_model: Optional[str] = typer.Option(None, "--judge-model"),
        weak_n: int = typer.Option(3, "--weak-n", help="Weak solver invocations."),
        strong_n: int = typer.Option(3, "--strong-n", help="Strong solver invocations."),
        feed_karma: bool = typer.Option(
            False,
            "--feed-karma",
            help=(
                "Record each round as a KarmaEntry (regret on rejection) so "
                "the autotune `autodata` lane picks up gate failures."
            ),
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON summary."),
    ) -> None:
        """Generate AutoData QA items from one or more grounded source files."""

        from brain.autodata import AutoDataConfig, AutoDataLoop
        from brain.autodata.store import AutoDataStore

        if not sources:
            typer.echo("no sources supplied", err=True)
            raise typer.Exit(1)

        settings = get_settings()
        primary_provider = (
            settings.resilience.providers[0]
            if settings.resilience.providers
            else "anthropic"
        )

        cfg = AutoDataConfig(
            challenger_provider=challenger_provider or primary_provider,
            challenger_model=challenger_model,
            qv_provider=challenger_provider or primary_provider,
            qv_model=challenger_model,
            judge_provider=judge_provider or primary_provider,
            judge_model=judge_model,
            strong_provider=strong_provider or primary_provider,
            strong_model=strong_model,
            weak_provider=weak_provider or primary_provider,
            weak_model=weak_model,
            weak_invocations=weak_n,
            strong_invocations=strong_n,
            max_rounds=max_rounds,
        )

        out_root = out or (settings.paths.state_dir / "autodata")
        store = AutoDataStore(out_root)

        # Event-log hook
        try:
            from brain.cli._factory import get_event_log

            event_log = get_event_log()
        except Exception:
            event_log = None

        def _emit(event_type: str, payload: dict) -> None:
            if event_log is None:
                return
            try:
                event_log.log_event(
                    event_type=event_type,
                    actor="autodata",
                    inputs={"run_id": store.run_id},
                    outputs=payload,
                )
            except Exception:
                logger.debug("event_log.log_event failed", exc_info=True)

        karma_feed_cb = None
        if feed_karma:
            try:
                from brain.antahkarana.builder import build_stack
                from brain.antahkarana.config import AntahkaranaConfig
                from brain.autodata import make_karma_feed

                ak_cfg = AntahkaranaConfig()
                stack = build_stack(settings.paths.db_path, ak_cfg)
                ledger = getattr(stack, "_karma_ledger", None)
                if ledger is None:
                    logger.warning(
                        "--feed-karma requested but karma layer is disabled in AntahkaranaConfig"
                    )
                else:
                    karma_feed_cb = make_karma_feed(ledger)
            except Exception as exc:  # noqa: BLE001
                logger.warning("--feed-karma requested but unavailable: %s", exc)

        loop = AutoDataLoop.from_config(cfg, event_logger=_emit, karma_feed=karma_feed_cb)

        results = []
        for path in sources:
            text = path.read_text(encoding="utf-8")
            res = loop.generate_for_source(
                source_text=text, source_id=path.stem, title=path.name
            )
            store.save_result(res)
            results.append(res)
            if not json_out:
                status = "ACCEPTED" if res.accepted else "rejected"
                typer.echo(
                    f"{path.name}: {status} after {res.total_rounds} rounds "
                    f"(accepted_round={res.final_accepted_round})"
                )

        store.write_index(results)

        if json_out:
            typer.echo(
                json.dumps(
                    {
                        "run_id": store.run_id,
                        "run_dir": str(store.run_dir),
                        "total_sources": len(results),
                        "accepted": sum(1 for r in results if r.accepted),
                    },
                    indent=2,
                )
            )
        else:
            typer.echo(
                f"\nrun {store.run_id}: {sum(1 for r in results if r.accepted)}/{len(results)} accepted"
            )
            typer.echo(f"results: {store.run_dir}")

    @app.command("meta-optimize")
    def meta_optimize(
        train: list[Path] = typer.Option(
            ..., "--train", help="Training source files (used by mutation evaluator)."
        ),
        validate: list[Path] = typer.Option(
            ..., "--validate", help="Validation source files (used to score variants)."
        ),
        iterations: int = typer.Option(
            5, "--iterations", help="Number of mutate-evaluate rounds."
        ),
        temperature: float = typer.Option(
            0.1, "--temperature", help="Boltzmann sampling temperature."
        ),
        seed: int = typer.Option(0, "--seed"),
        max_rounds: int = typer.Option(4, "--max-rounds", help="Per-source budget."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Run the AutoData meta-optimizer over harness variants.

        Variants are scored by ``accepted / total`` on the validation set.
        Boltzmann sampling at ``temperature`` selects parents; mutants are
        accepted iff their validation score strictly exceeds the parent's.
        """

        from brain.autodata import AutoDataConfig, AutoDataLoop, MetaOptimizer
        from brain.autodata.meta import HarnessVariant, make_validation_evaluator
        from brain.autodata.agents import (
            ChallengerAgent,
            JudgeAgent,
            QualityVerifierAgent,
            StrongSolverAgent,
            WeakSolverAgent,
        )
        from brain.providers import make_provider

        settings = get_settings()
        primary_provider = (
            settings.resilience.providers[0]
            if settings.resilience.providers
            else "anthropic"
        )

        # Concrete providers materialized once and reused across variants.
        challenger_p = make_provider(primary_provider, None)
        qv_p = make_provider(primary_provider, None)
        judge_p = make_provider(primary_provider, None)
        weak_p = make_provider(primary_provider, None)
        strong_p = make_provider(primary_provider, None)

        base_cfg = AutoDataConfig(
            challenger_provider=primary_provider,
            qv_provider=primary_provider,
            judge_provider=primary_provider,
            strong_provider=primary_provider,
            weak_provider=primary_provider,
            max_rounds=max_rounds,
        )

        validation_sources = [
            (p.stem, p.name, p.read_text(encoding="utf-8")) for p in validate
        ]

        def _loop_for_variant(variant: HarnessVariant) -> AutoDataLoop:
            cfg = base_cfg.model_copy(update={"acceptance": variant.acceptance})
            return AutoDataLoop(
                challenger=ChallengerAgent(
                    provider=challenger_p, system_prompt=variant.challenger_prompt
                ),
                qv=QualityVerifierAgent(
                    provider=qv_p, system_prompt=variant.qv_prompt
                ),
                weak_solver=WeakSolverAgent(provider=weak_p),
                strong_solver=StrongSolverAgent(provider=strong_p),
                judge=JudgeAgent(provider=judge_p),
                config=cfg,
            )

        evaluator = make_validation_evaluator(
            loop_factory=_loop_for_variant,
            validation_sources=validation_sources,
        )

        opt = MetaOptimizer(
            base_config=base_cfg,
            evaluator=evaluator,
            temperature=temperature,
            seed=seed,
        )
        best = opt.run(iterations=iterations)

        if json_out:
            typer.echo(
                json.dumps(
                    {
                        "best_variant_id": best.variant_id,
                        "best_score": best.score,
                        "history": opt.history,
                    },
                    indent=2,
                )
            )
        else:
            typer.echo(f"best variant: {best.variant_id} (score={best.score:.3f})")
            typer.echo(f"history entries: {len(opt.history)}")

    @app.command("propose-validate")
    def propose_validate(
        pack: str = typer.Option("core", "--pack", help="Autotune fixture pack."),
        iterations: int = typer.Option(30, "--iterations", help="Meta-opt iterations."),
        seed: int = typer.Option(0, "--seed", help="Meta-opt RNG seed."),
        temperature: float = typer.Option(0.1, "--temperature"),
        apply: bool = typer.Option(
            False,
            "--apply",
            help=(
                "Write tuning.yaml and create an autotune-style commit if the lane judges accept. "
                "Without --apply, prints the verdict only."
            ),
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Meta-optimizer proposes; autotune lane judges; commit only if accepted.

        Pipeline:

          1. Run :class:`MetaOptimizer` against the autotune fixture (~0.03s).
          2. Take its best variant.
          3. Score baseline and candidate with :class:`AutoDataEvaluator`
             — same evaluator the autotune ``autodata`` lane runs.
          4. Hand both to ``evaluate_ensemble`` for the full judge verdict
             (metric, contract, regression, pairwise + complexity tax).
          5. Print the verdict; commit only with ``--apply``.
        """

        import subprocess
        from brain.autodata.proposer import (
            apply_variant,
            propose_with_meta_optimizer,
            validate_with_lane,
        )

        repo_root = Path("/opt/SecondBrain")
        fixture_path = (
            repo_root / "brain" / "autotune" / "fixtures" / f"autodata.{pack}.yaml"
        )
        if not fixture_path.exists():
            typer.echo(f"fixture not found: {fixture_path}", err=True)
            raise typer.Exit(1)

        proposal = propose_with_meta_optimizer(
            fixture_path=fixture_path,
            iterations=iterations,
            seed=seed,
            temperature=temperature,
        )
        verdict = validate_with_lane(
            variant=proposal.best, repo_root=repo_root, pack=pack
        )

        if json_out:
            typer.echo(
                json.dumps(
                    {
                        "proposal": {
                            "iterations": proposal.iterations,
                            "accepted": proposal.accepted_count,
                            "rejected": proposal.rejected_count,
                            "best_score": proposal.best.score,
                            "tuning": proposal.best.tuning,
                        },
                        "validation": {
                            "accepted": verdict.accepted,
                            "baseline_metric": verdict.baseline.primary_metric_value,
                            "candidate_metric": verdict.candidate.primary_metric_value,
                            "raw_gain": verdict.decision.raw_primary_gain,
                            "effective_gain": verdict.decision.effective_primary_gain,
                            "complexity_penalty": verdict.decision.complexity_penalty,
                            "guard_failures": verdict.decision.guard_failures,
                            "ensemble_reasons": verdict.ensemble.reasons,
                        },
                        "applied": apply,
                    },
                    indent=2,
                )
            )
        else:
            typer.echo(f"Meta-optimizer ({proposal.iterations} iters):")
            typer.echo(
                f"  best score:        {proposal.best.score:.3f}  "
                f"(accepted={proposal.accepted_count}, rejected={proposal.rejected_count})"
            )
            typer.echo(f"  best variant:      {proposal.best.variant_id} "
                       f"({proposal.best.notes})")
            typer.echo(f"  proposed tuning:   {proposal.best.tuning.get('acceptance')}")
            typer.echo("")
            typer.echo("Autotune lane validation:")
            typer.echo(
                f"  baseline:          {verdict.baseline.primary_metric_value:.3f}  "
                f"candidate: {verdict.candidate.primary_metric_value:.3f}"
            )
            typer.echo(
                f"  raw_gain:          {verdict.decision.raw_primary_gain:+.3f}  "
                f"effective: {verdict.decision.effective_primary_gain:+.3f}  "
                f"complexity_tax: {verdict.decision.complexity_penalty:.3f}"
            )
            typer.echo(
                f"  ensemble accepted: {verdict.accepted}  "
                f"reasons: {verdict.ensemble.reasons}"
            )
            for j in verdict.ensemble.judges:
                typer.echo(
                    f"    judge={j.judge:10s} status={j.status:6s} "
                    f"score={j.score:+.3f} required={j.required}"
                )

        if apply:
            if not verdict.accepted:
                typer.echo("\nNot applying — lane judges rejected the proposal.", err=True)
                raise typer.Exit(2)
            target = apply_variant(
                variant=proposal.best, repo_root=repo_root, spec=verdict.spec
            )
            rel = str(target.relative_to(repo_root))
            # Stage; if no diff, the proposal already matches HEAD — no-op.
            subprocess.check_call(
                ["git", "-C", str(repo_root), "add", rel],
            )
            staged_diff = subprocess.run(
                ["git", "-C", str(repo_root), "diff", "--cached", "--quiet", "--", rel],
            )
            if staged_diff.returncode == 0:
                typer.echo(
                    "\nNothing to commit — proposal matches the current tuning on HEAD."
                )
                return
            msg = (
                f"autodata(propose-validate): meta-opt seed={seed} "
                f"score={proposal.best.score:.3f} → lane-validated "
                f"(gain={verdict.decision.raw_primary_gain:+.3f})"
            )
            subprocess.check_call(
                ["git", "-C", str(repo_root), "commit", "-m", msg],
            )
            typer.echo(f"\nApplied and committed: {msg}")

    @app.command("status")
    def status(
        run_dir: Path = typer.Argument(..., help="A run directory under state/autodata/")
    ) -> None:
        """Show summary for an existing AutoData run."""

        index_path = run_dir / "index.json"
        if not index_path.exists():
            typer.echo(f"no index.json at {index_path}", err=True)
            raise typer.Exit(1)
        typer.echo(index_path.read_text(encoding="utf-8"))

    @app.command("to-dataset")
    def to_dataset(
        run_dir: Path = typer.Argument(
            ..., help="A run directory under state/autodata/ containing accepted.jsonl"
        ),
        out: Path = typer.Option(
            ..., "--out", help="Output file (.csv | .jsonl | .json)."
        ),
        fmt: Optional[str] = typer.Option(
            None, "--format", help="Force format (csv|jsonl|json); inferred from suffix otherwise."
        ),
        dedup: bool = typer.Option(
            False, "--dedup", help="Drop near-duplicate questions before exporting."
        ),
        dedup_threshold: float = typer.Option(
            0.85, "--dedup-threshold", help="Token-Jaccard threshold for dedup."
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Export accepted AutoData items as a flat dataset (CSV/JSONL/JSON).

        The exported file uses a stable column schema (see
        ``brain.autodata.dataset_export.DATASET_COLUMNS``) so it can be
        consumed by ``brain.datasets`` (profile, clean, join, SQLite ingest)
        or any external training pipeline.
        """

        from brain.autodata.dataset_export import export_run

        if not run_dir.exists():
            typer.echo(f"run_dir does not exist: {run_dir}", err=True)
            raise typer.Exit(1)
        try:
            report = export_run(
                run_dir,
                output=out,
                format=fmt,
                dedup=dedup,
                dedup_threshold=dedup_threshold,
            )
        except ValueError as exc:
            typer.echo(f"to-dataset: {exc}", err=True)
            raise typer.Exit(1)

        if json_out:
            typer.echo(json.dumps(report.to_dict(), indent=2))
        else:
            typer.echo(
                f"Exported {report.rows_output} rows to {report.output_path} "
                f"(format={report.format}, dropped {report.duplicates_dropped} dupes)"
            )

    @app.command("profile")
    def profile(
        run_dir: Path = typer.Argument(
            ..., help="A run directory under state/autodata/ containing accepted.jsonl"
        ),
        dedup: bool = typer.Option(
            False, "--dedup", help="Drop near-duplicates before profiling."
        ),
        dedup_threshold: float = typer.Option(0.85, "--dedup-threshold"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Profile an AutoData run via ``brain.datasets.profile_dataset``.

        Exports accepted items to a temp JSONL, then runs the standard
        column profiler (null rates, dtype inference, candidate keys,
        sample values). Useful before training to confirm row counts and
        catch surprises (e.g., empty contexts, missing rubrics).
        """

        from brain.autodata.dataset_export import profile_run

        if not run_dir.exists():
            typer.echo(f"run_dir does not exist: {run_dir}", err=True)
            raise typer.Exit(1)
        report, data_profile = profile_run(
            run_dir, dedup=dedup, dedup_threshold=dedup_threshold
        )
        if json_out:
            typer.echo(
                json.dumps(
                    {"export": report.to_dict(), "profile": data_profile.to_dict()},
                    indent=2,
                )
            )
            return

        typer.echo(f"AutoData profile — {run_dir}")
        typer.echo(
            f"  rows: {data_profile.rows} cols: {data_profile.cols}  "
            f"(exported via {report.format}, dropped {report.duplicates_dropped} dupes)"
        )
        typer.echo("  columns:")
        for col in data_profile.columns:
            typer.echo(
                f"    {col.name:24s}  dtype={col.dtype:6s} null={col.null_rate:.0%} "
                f"unique={col.unique_count}"
            )
        if data_profile.candidate_keys:
            typer.echo(f"  candidate keys: {', '.join(data_profile.candidate_keys)}")
        if data_profile.caveats:
            typer.echo("  caveats:")
            for caveat in data_profile.caveats:
                typer.echo(f"    • {caveat}")

    @app.command("fixture-init")
    def fixture_init(
        globs: list[str] = typer.Argument(
            ...,
            help=(
                "One or more glob patterns relative to the repo root "
                "(e.g. 'vault/01_projects/*.md'). All matched files become "
                "fixture sources."
            ),
        ),
        out: Path = typer.Option(
            ..., "--out", help="Where to write the fixture YAML."
        ),
        name: Optional[str] = typer.Option(
            None,
            "--name",
            help="Fixture name (defaults to autodata.<output-stem>).",
        ),
        weak_score: float = typer.Option(
            0.40,
            "--weak-score",
            help="Default judge score for weak-solver responses on each source.",
        ),
        strong_score: float = typer.Option(
            0.85,
            "--strong-score",
            help="Default judge score for strong-solver responses on each source.",
        ),
        root: Optional[Path] = typer.Option(
            None,
            "--root",
            help="Root for glob resolution (defaults to /opt/SecondBrain).",
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Bootstrap an autotune fixture from real markdown files.

        The autotune ``autodata`` lane normally runs against synthetic toy
        sources. This command produces a fixture YAML pointing at real vault
        markdown so the lane can validate tuning against the user's own data.
        Generated fixtures are deterministic — each source carries a templated
        rubric and configurable per-source weak/strong scores. Hand-edit the
        generated YAML to raise quality before running ``sb autotune run autodata``.
        """

        from brain.autodata.fixture_init import scaffold_fixture_from_vault

        root_path = root or Path("/opt/SecondBrain")
        try:
            written, sources = scaffold_fixture_from_vault(
                globs=list(globs),
                output=out,
                name=name,
                root=root_path,
                weak_score=weak_score,
                strong_score=strong_score,
            )
        except ValueError as exc:
            typer.echo(f"fixture-init: {exc}", err=True)
            raise typer.Exit(1)

        if json_out:
            typer.echo(
                json.dumps(
                    {
                        "fixture_path": str(written),
                        "source_count": len(sources),
                        "sources": [{"id": s.id, "title": s.title, "path": str(s.path)} for s in sources],
                    },
                    indent=2,
                )
            )
        else:
            typer.echo(f"Wrote fixture: {written}")
            typer.echo(f"  {len(sources)} sources discovered:")
            for s in sources:
                typer.echo(f"    {s.id:30s}  {s.path.relative_to(root_path) if s.path.is_relative_to(root_path) else s.path}")
            typer.echo("")
            typer.echo("Next step: sb autotune run autodata --pack " + str(written))

    @app.command("diversity")
    def diversity(
        run_dir: Path = typer.Argument(
            ..., help="A run directory under state/autodata/ containing accepted.jsonl"
        ),
        dedup_threshold: float = typer.Option(
            0.85,
            "--dedup-threshold",
            help="Token-Jaccard threshold for clustering near-duplicate questions.",
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Dataset-level analysis of an AutoData run.

        Computes source coverage, question-type and reasoning-skill
        histograms, rubric-criterion frequency, and near-duplicate clusters
        of accepted questions. Pure analysis — no LLM calls.
        """

        from brain.autodata.diversity import analyze_run

        if not run_dir.exists():
            typer.echo(f"run_dir does not exist: {run_dir}", err=True)
            raise typer.Exit(1)

        report = analyze_run(run_dir, near_duplicate_threshold=dedup_threshold)
        payload = report.to_dict()

        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        typer.echo(f"AutoData diversity report — {run_dir}")
        typer.echo(f"  total_items:           {report.total_items}")
        typer.echo(
            f"  distinct_sources:      {report.distinct_sources} "
            f"({report.source_coverage:.0%} coverage)"
        )
        typer.echo(f"  effective_size:        {report.effective_size} "
                   f"(after collapsing {report.total_items - report.effective_size} near-dupes)")
        typer.echo("")
        typer.echo("  question types:")
        for qtype, count in sorted(
            report.question_type_counts.items(), key=lambda kv: -kv[1]
        ):
            typer.echo(f"    {qtype:14s}  {count}")
        if report.reasoning_skill_counts:
            typer.echo("  top reasoning skills:")
            for skill, count in sorted(
                report.reasoning_skill_counts.items(), key=lambda kv: -kv[1]
            )[:10]:
                typer.echo(f"    {skill:30s}  {count}")
        if report.rubric_criterion_counts:
            typer.echo("  top rubric criteria:")
            for crit, count in sorted(
                report.rubric_criterion_counts.items(), key=lambda kv: -kv[1]
            )[:10]:
                typer.echo(f"    {crit:30s}  {count}")
        if report.near_duplicate_groups:
            typer.echo(
                f"  near-duplicate clusters (Jaccard >= {dedup_threshold}):"
            )
            for g in report.near_duplicate_groups[:10]:
                typer.echo(
                    f"    cluster of {len(g.member_indices)} (max_sim={g.max_similarity:.2f}):"
                )
                typer.echo(f"      rep[{g.representative_idx}]: {g.representative_question[:90]}")
                for idx, q in zip(g.member_indices[1:], g.member_questions[1:]):
                    typer.echo(f"      dup[{idx}]: {q[:90]}")
        else:
            typer.echo("  near-duplicate clusters: none")


__all__ = ["register"]
