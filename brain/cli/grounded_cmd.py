"""CLI commands for grounded reasoning subsystem."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer

from brain.cli._factory import get_event_log
from brain.cli._input import InputResolutionError, resolve_input
from brain.config import get_settings


def register(app: typer.Typer) -> None:
    """Register grounded reasoning commands."""

    @app.command("answer")
    def grounded_answer(
        question: str = typer.Argument(..., help="Question to answer with grounded reasoning"),
        corpus_id: str = typer.Option("default", help="Corpus to search"),
        top_k: int = typer.Option(5, help="Number of chunks per retrieval"),
        max_steps: int = typer.Option(10, help="Maximum reasoning steps"),
        provider: Optional[str] = typer.Option(None, help="LLM provider name"),
        model: Optional[str] = typer.Option(None, help="Model name"),
        parallel: int = typer.Option(
            0, "--parallel", "-p", help="Number of parallel rollouts (0=disabled)"
        ),
        show_trace: bool = typer.Option(False, "--trace", help="Show full reasoning trace"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Answer a question using grounded reasoning over a local corpus."""
        from brain.grounded.harness.agent import GroundedAgent
        from brain.grounded.observability.metrics import compute_trajectory_metrics
        from brain.grounded.plugins import (
            CitationEnforcementPlugin,
            CompressionPlugin,
            TerminationPlugin,
        )
        from brain.grounded.store.rollouts import RolloutStore

        try:
            question = resolve_input(question)
        except InputResolutionError as exc:
            typer.echo(f"Input error: {exc}", err=True)
            raise typer.Exit(1)

        settings = get_settings()
        persist_dir = settings.paths.chroma_dir
        rollout_store = RolloutStore(settings.paths.state_dir / "grounded_rollouts.db")

        # Auto-resolve provider from settings when not explicitly passed
        resolved_provider = provider
        if resolved_provider is None and settings.resilience.providers:
            resolved_provider = settings.resilience.providers[0]

        plugins = [
            TerminationPlugin(max_steps=max_steps, max_retrievals=5),
            CompressionPlugin(token_threshold=4000),
            CitationEnforcementPlugin(),
        ]

        agent = GroundedAgent(
            provider_name=resolved_provider,
            model=model,
            plugins=plugins,
            max_steps=max_steps,
            corpus_id=corpus_id,
            persist_dir=persist_dir,
            top_k=top_k,
            event_log=get_event_log(),
        )

        if parallel > 1:
            from brain.grounded.serving.parallel_thinking import parallel_answer

            traj = parallel_answer(question, agent, n_rollouts=parallel)
        else:
            traj = agent.answer(question)

        score = 0.0
        if traj.judge_outputs:
            score = sum(item.score for item in traj.judge_outputs) / len(traj.judge_outputs)
        rollout_store.save(traj, score=score)

        if json_out:
            metrics = compute_trajectory_metrics(traj)
            output = {
                "answer": traj.final_answer,
                "citations": [c.model_dump() for c in traj.citations],
                "metrics": metrics,
                "trajectory_id": traj.trajectory_id,
                "termination_reason": traj.termination_reason,
            }
            if show_trace:
                output["steps"] = [s.model_dump(mode="json") for s in traj.steps]
            typer.echo(json.dumps(output, indent=2))
        else:
            typer.echo(traj.final_answer)
            if traj.citations:
                typer.echo(f"\nCitations: {len(traj.citations)} sources")
                for c in traj.citations[:5]:
                    typer.echo(f"  [{c.chunk_id}] {c.source_path} (score={c.score:.3f})")
            if show_trace:
                typer.echo(f"\nTrace ({len(traj.steps)} steps):")
                for step in traj.steps:
                    label = step.kind.value.upper()
                    content = (
                        step.content[:120] + "..." if len(step.content) > 120 else step.content
                    )
                    typer.echo(f"  {step.step_index}: [{label}] {content}")

    @app.command("eval")
    def grounded_eval(
        tasks_dir: Optional[str] = typer.Option(None, help="Path to eval tasks directory"),
        provider: Optional[str] = typer.Option(None, help="LLM provider name"),
        model: Optional[str] = typer.Option(None, help="Model name"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run the grounded reasoning eval suite."""
        from brain.evals.paths import eval_fixture_path, resolve_eval_fixture_path
        from brain.grounded.evals.reporting import format_summary_text
        from brain.grounded.evals.suite import load_eval_tasks, run_eval_suite
        from brain.grounded.harness.agent import GroundedAgent
        from brain.grounded.plugins import CompressionPlugin, TerminationPlugin
        from brain.grounded.store.rollouts import RolloutStore

        settings = get_settings()
        rollout_store = RolloutStore(settings.paths.state_dir / "grounded_rollouts.db")

        resolved_provider = provider
        if resolved_provider is None and settings.resilience.providers:
            resolved_provider = settings.resilience.providers[0]

        if tasks_dir:
            eval_dir = resolve_eval_fixture_path(Path(tasks_dir))
        else:
            eval_dir = eval_fixture_path("grounded_reasoning")

        tasks = load_eval_tasks(eval_dir)
        if not tasks:
            typer.echo("No eval tasks found.", err=True)
            raise typer.Exit(1)

        plugins = [
            TerminationPlugin(max_steps=10, max_retrievals=5),
            CompressionPlugin(token_threshold=4000),
        ]

        agent = GroundedAgent(
            provider_name=resolved_provider,
            model=model,
            plugins=plugins,
            persist_dir=settings.paths.chroma_dir,
            event_log=get_event_log(),
        )

        result = run_eval_suite(tasks, agent)
        summary = result.summary()
        for item in result.results:
            rollout_store.save(item.trajectory, score=item.score)

        if json_out:
            typer.echo(json.dumps(summary, indent=2))
        else:
            typer.echo(format_summary_text(summary))

    @app.command("synth")
    def grounded_synth(
        seeds: list[str] = typer.Argument(None, help="Seed queries for QA generation"),
        output: str = typer.Option(
            "data/grounded/synthetic/qa_pairs.jsonl", help="Output JSONL path"
        ),
        provider: Optional[str] = typer.Option(None, help="LLM provider name"),
        model: Optional[str] = typer.Option(None, help="Model name"),
        top_k: int = typer.Option(5, help="Chunks per seed retrieval"),
    ) -> None:
        """Generate synthetic grounded QA dataset from corpus."""
        from brain.grounded.synthesis.dedup import dedup_qa_pairs
        from brain.grounded.synthesis.qa_generator import QAGenerator

        settings = get_settings()
        gen = QAGenerator(
            provider_name=provider,
            model=model,
            persist_dir=settings.paths.chroma_dir,
            event_log=get_event_log(),
        )

        if not seeds:
            typer.echo("Provide at least one seed query.", err=True)
            raise typer.Exit(1)

        pairs = []
        for seed in seeds:
            qa = gen.generate_from_seed(seed, top_k=top_k)
            if qa:
                pairs.append(qa)
                typer.echo(f"Generated QA for: {seed}")

        pairs = dedup_qa_pairs(pairs)

        out_path = Path(output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "w") as f:
            for qa in pairs:
                f.write(qa.model_dump_json() + "\n")

        typer.echo(f"Wrote {len(pairs)} QA pairs to {out_path}")

    @app.command("replay")
    def grounded_replay(
        trajectory_id: Optional[str] = typer.Argument(None, help="Trajectory ID to inspect"),
        task_family: str = typer.Option("", help="Filter by task family"),
        limit: int = typer.Option(20, help="Number of trajectories to list"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Inspect stored grounded reasoning trajectories."""
        from brain.grounded.store.rollouts import RolloutStore

        settings = get_settings()
        db_path = settings.paths.state_dir / "grounded_rollouts.db"
        store = RolloutStore(db_path)

        if trajectory_id:
            traj = store.load(trajectory_id)
            if traj is None:
                typer.echo(f"Trajectory {trajectory_id} not found.", err=True)
                raise typer.Exit(1)
            if json_out:
                typer.echo(traj.model_dump_json(indent=2))
            else:
                typer.echo(f"ID: {traj.trajectory_id}")
                typer.echo(f"Prompt: {traj.prompt}")
                typer.echo(f"Answer: {traj.final_answer[:200]}")
                typer.echo(f"Steps: {len(traj.steps)}, Searches: {traj.search_count()}")
                typer.echo(f"Termination: {traj.termination_reason}")
        else:
            rows = store.list_trajectories(task_family=task_family, limit=limit)
            if json_out:
                typer.echo(json.dumps(rows, indent=2))
            else:
                if not rows:
                    typer.echo("No trajectories found.")
                    return
                for row in rows:
                    typer.echo(
                        f"  {row['trajectory_id']}  "
                        f"family={row.get('task_family', '')}  "
                        f"score={row.get('score', 0):.3f}  "
                        f"steps={row.get('step_count', 0)}  "
                        f"searches={row.get('search_count', 0)}"
                    )

    def _group_by_family(rows: list[dict]) -> dict[str, dict]:
        families: dict[str, list[dict]] = {}
        for r in rows:
            fam = r.get("task_family", "") or "(none)"
            families.setdefault(fam, []).append(r)
        result = {}
        for fam, items in sorted(families.items()):
            scores = [i.get("score", 0) for i in items]
            result[fam] = {
                "count": len(items),
                "avg_score": round(sum(scores) / len(scores), 4) if scores else 0,
                "best_score": max(scores) if scores else 0,
            }
        return result

    @app.command("report")
    def grounded_report(
        last: int = typer.Option(
            20, "--last", "-n", help="Number of recent trajectories to include"
        ),
        task_family: str = typer.Option("", "--family", help="Filter by task family"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show score trends and aggregate metrics across grounded reasoning runs."""
        from brain.grounded.store.rollouts import RolloutStore

        settings = get_settings()
        db_path = settings.paths.state_dir / "grounded_rollouts.db"

        if not db_path.is_file():
            typer.echo("No grounded rollout data found. Run 'sb grounded eval' first.")
            return

        store = RolloutStore(db_path)
        rows = store.list_trajectories(task_family=task_family, limit=last)
        total = store.count(task_family=task_family)

        if not rows:
            typer.echo("No trajectories found.")
            return

        if json_out:
            scores = [r.get("score", 0) for r in rows]
            avg_score = sum(scores) / len(scores) if scores else 0
            typer.echo(
                json.dumps(
                    {
                        "total_trajectories": total,
                        "shown": len(rows),
                        "avg_score": round(avg_score, 4),
                        "by_family": _group_by_family(rows),
                    },
                    indent=2,
                )
            )
            return

        # Group by task family
        families: dict[str, list[dict]] = {}
        for r in rows:
            fam = r.get("task_family", "") or "(none)"
            families.setdefault(fam, []).append(r)

        typer.echo(f"Grounded Reasoning Report ({len(rows)}/{total} trajectories)\n")
        for fam, items in sorted(families.items()):
            scores = [i.get("score", 0) for i in items]
            avg = sum(scores) / len(scores) if scores else 0
            best = max(scores) if scores else 0
            steps = [i.get("step_count", 0) for i in items]
            avg_steps = sum(steps) / len(steps) if steps else 0
            typer.echo(f"  {fam}:")
            typer.echo(
                f"    runs={len(items)}  avg_score={avg:.3f}  best={best:.3f}  avg_steps={avg_steps:.1f}"  # noqa: E501
            )

        all_scores = [r.get("score", 0) for r in rows]
        overall_avg = sum(all_scores) / len(all_scores) if all_scores else 0
        typer.echo(f"\n  Overall: avg_score={overall_avg:.3f}  total_runs={total}")
