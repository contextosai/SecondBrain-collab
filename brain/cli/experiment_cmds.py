"""Dataset and experiment management commands.

Commands registered on two sub-Typers:

  sb dataset list
  sb dataset show <name> [--version N]
  sb dataset seed

  sb experiment list
  sb experiment run --dataset <name> [--version N] --task ask --name <label>
  sb experiment show <id>
  sb experiment compare <id1> <id2>
"""

from __future__ import annotations

from typing import Optional

import typer
from rich.table import Table

from brain.cli._factory import _ensure_initialized, console

# ---------------------------------------------------------------------------
# Dataset commands
# ---------------------------------------------------------------------------


def register_dataset(dataset_app: typer.Typer) -> None:
    @dataset_app.command("list")
    def dataset_list():
        """List all versioned datasets."""
        from brain.eval.datasets import list_datasets

        rows = list_datasets()
        if not rows:
            console.print("[yellow]No datasets found.[/yellow]")
            console.print("Run [cyan]sb dataset seed[/cyan] to create the qa-baseline dataset.")
            return
        table = Table(title="Datasets", show_lines=False)
        table.add_column("Name", style="cyan")
        table.add_column("Ver", justify="right")
        table.add_column("Examples", justify="right")
        table.add_column("Created", style="dim")
        table.add_column("Description")
        for r in rows:
            table.add_row(
                r["name"],
                str(r["version"]),
                str(r["example_count"]),
                str(r["created_at"])[:19].replace("T", " "),
                r["description"] or "",
            )
        console.print(table)

    @dataset_app.command("show")
    def dataset_show(
        name: str = typer.Argument(..., help="Dataset name"),
        version: Optional[int] = typer.Option(
            None, "--version", "-v", help="Version (default: latest)"
        ),
        limit: int = typer.Option(5, "--limit", "-n", help="Max examples to show"),
    ):
        """Show examples from a dataset version."""
        from brain.eval.datasets import Dataset

        try:
            ds = Dataset.load(name, version, None) if version else Dataset.load_latest(name)
        except FileNotFoundError as e:
            console.print(f"[red]{e}[/red]")
            raise typer.Exit(1)

        console.print(f"\n[bold cyan]{ds.name}[/bold cyan] v{ds.version} — {len(ds)} examples")
        if ds.description:
            console.print(f"[dim]{ds.description}[/dim]")
        console.print()

        for i, ex in enumerate(ds.examples[:limit], 1):
            console.print(f"[bold]{i}.[/bold] [cyan]input:[/cyan] {ex.input}")
            if ex.output:
                console.print(f"   [green]output:[/green] {ex.output}")
            if ex.metadata:
                console.print(f"   [dim]meta:[/dim] {ex.metadata}")
            console.print()

        if len(ds) > limit:
            console.print(
                f"[dim]… {len(ds) - limit} more examples (use --limit to show more)[/dim]"
            )

    @dataset_app.command("seed")
    def dataset_seed(
        force: bool = typer.Option(
            False, "--force", help="Seed even if qa-baseline already exists"
        ),
    ):
        """Seed the qa-baseline dataset from vault content."""
        from brain.eval.datasets import Dataset, list_datasets

        existing = [r for r in list_datasets() if r["name"] == "qa-baseline"]
        if existing and not force:
            console.print(
                f"[yellow]qa-baseline already exists (v{max(r['version'] for r in existing)}).[/yellow]"  # noqa: E501
            )
            console.print("Use [cyan]--force[/cyan] to create a new version.")
            return

        _ensure_initialized()
        examples = _build_qa_baseline_examples()

        ds = Dataset.create(
            "qa-baseline",
            examples,
            description="Baseline Q&A pairs drawn from vault projects, decisions, and incidents.",
        )
        console.print(f"[green]Seeded:[/green] {ds.name} v{ds.version} with {len(ds)} examples")
        console.print(f"[dim]{ds.jsonl_path()}[/dim]")


# ---------------------------------------------------------------------------
# Experiment commands
# ---------------------------------------------------------------------------


def register_experiment(experiment_app: typer.Typer) -> None:
    @experiment_app.command("list")
    def experiment_list(limit: int = typer.Option(20, "--limit", "-n")):
        """List saved experiment runs."""
        from brain.eval.experiments import list_experiments

        rows = list_experiments()[:limit]
        if not rows:
            console.print("[yellow]No experiments found.[/yellow]")
            console.print("Run [cyan]sb experiment run --dataset qa-baseline --task ask[/cyan]")
            return
        table = Table(title="Experiments", show_lines=False)
        table.add_column("ID", style="cyan", no_wrap=True)
        table.add_column("Task")
        table.add_column("Dataset")
        table.add_column("Ver", justify="right")
        table.add_column("Examples", justify="right")
        table.add_column("Scores")
        for r in rows:
            scores_str = "  ".join(f"{k}={v:.2f}" for k, v in sorted(r["aggregate"].items()))
            table.add_row(
                r["experiment_id"],
                r["task_name"],
                r["dataset_name"],
                str(r["dataset_version"]),
                str(r["example_count"]),
                scores_str or "—",
            )
        console.print(table)

    @experiment_app.command("run")
    def experiment_run(
        dataset: str = typer.Option("qa-baseline", "--dataset", "-d", help="Dataset name"),
        version: Optional[int] = typer.Option(
            None, "--version", "-v", help="Dataset version (default: latest)"
        ),
        task: str = typer.Option("ask", "--task", "-t", help="Task to evaluate: 'ask'"),
        name: str = typer.Option(
            "", "--name", "-n", help="Label for this run (auto-generated if omitted)"
        ),
        top_k: int = typer.Option(5, "--top-k", help="Retrieval top-k"),
    ):
        """Run an experiment: evaluate a task against a dataset with built-in evaluators."""
        from brain.eval.datasets import Dataset
        from brain.eval.experiments import run_experiment

        try:
            ds = Dataset.load(dataset, version, None) if version else Dataset.load_latest(dataset)
        except FileNotFoundError as e:
            console.print(f"[red]{e}[/red]")
            console.print("Run [cyan]sb dataset seed[/cyan] first.")
            raise typer.Exit(1)

        task_name = name or f"{task}-{dataset}"

        if task == "ask":
            task_fn = _make_ask_task(top_k=top_k)
            evaluators = [_retrieval_quality_evaluator]
        else:
            console.print(f"[red]Unknown task: {task!r}. Supported: 'ask'[/red]")
            raise typer.Exit(1)

        console.print(
            f"Running [cyan]{task_name}[/cyan] on {ds.name} v{ds.version} ({len(ds)} examples)…"
        )

        with console.status("Evaluating…"):
            run = run_experiment(ds, task_fn, evaluators, task_name=task_name)

        console.print(f"\n[green]Done:[/green] {run.experiment_id}")
        console.print(run.summary())

    @experiment_app.command("show")
    def experiment_show(
        experiment_id: str = typer.Argument(..., help="Experiment ID"),
        limit: int = typer.Option(5, "--limit", "-n", help="Max results to show"),
    ):
        """Show detailed results for an experiment run."""
        from brain.eval.experiments import ExperimentRun

        try:
            run = ExperimentRun.load(experiment_id)
        except FileNotFoundError as e:
            console.print(f"[red]{e}[/red]")
            raise typer.Exit(1)

        console.print(run.summary())
        console.print()

        for r in run.results[:limit]:
            console.print(f"[bold]Example {r.example_index + 1}[/bold]")
            console.print(f"  input:    {r.input}")
            console.print(f"  expected: {r.expected_output}")
            console.print(f"  actual:   {r.actual_output}")
            for s in r.scores:
                icon = "✓" if s["score"] >= 0.5 else "✗"
                console.print(
                    f"  {icon} {s['name']}={s['score']:.2f} ({s['label']}) — {s['explanation'][:80]}"  # noqa: E501
                )
            if r.error:
                console.print(f"  [red]error:[/red] {r.error[:120]}")
            console.print()

        if len(run.results) > limit:
            console.print(
                f"[dim]… {len(run.results) - limit} more (use --limit to show more)[/dim]"
            )

    @experiment_app.command("compare")
    def experiment_compare(
        id_a: str = typer.Argument(..., help="Baseline experiment ID"),
        id_b: str = typer.Argument(..., help="Candidate experiment ID"),
    ):
        """Compare two experiment runs side-by-side."""
        from brain.eval.experiments import ExperimentRun, compare_experiments

        try:
            run_a = ExperimentRun.load(id_a)
            run_b = ExperimentRun.load(id_b)
        except FileNotFoundError as e:
            console.print(f"[red]{e}[/red]")
            raise typer.Exit(1)

        cmp = compare_experiments(run_a, run_b)
        console.print(cmp.summary())

        winner_msg = {
            "run_a": f"[yellow]Baseline ({id_a[:30]}) wins.[/yellow]",
            "run_b": f"[green]Candidate ({id_b[:30]}) wins — promote if evaluators agree.[/green]",
            "tie": "[dim]Tie — no meaningful difference detected.[/dim]",
        }[cmp.winner]
        console.print(winner_msg)


# ---------------------------------------------------------------------------
# Task factories (kept light — no network calls for the CLI layer)
# ---------------------------------------------------------------------------


def _make_ask_task(*, top_k: int = 5):
    """Return a task function that runs the vault retrieval pipeline."""

    def task(example):
        try:
            from brain.config import get_settings
            from brain.retrieve import HybridRetriever
            from brain.state import VectorStore

            settings = get_settings()
            vs = VectorStore(
                settings.paths.chroma_dir,
                model_name=settings.retrieval.embedding_model,
                fallback_model_names=settings.retrieval.embedding_fallback_models,
            )
            retriever = HybridRetriever(vs, settings.paths.vault)
            query = example.input.get("query", "")
            results = retriever.retrieve(query, top_k=top_k)
            top_content = results[0].content[:500] if results else ""
            return {
                "answer": top_content,
                "sources": [r.anchor for r in results[:3]],
                "fact_count": len(results),
            }
        except Exception as exc:
            return {"answer": "", "error": str(exc)}

    return task


def _retrieval_quality_evaluator(example, actual):
    """Wrap evaluate_retrieval_quality for use as an experiment evaluator."""
    from brain.eval.llm_eval import EvalScore

    facts = actual.get("fact_count", 0)
    # Construct lightweight proxy facts from fact_count + answer presence
    answer = actual.get("answer", "")
    proxy_score = min(1.0, facts / 5.0) if facts else (0.3 if answer else 0.0)
    label = "high_quality" if proxy_score >= 0.5 else "low_quality"
    return EvalScore(
        name="retrieval_quality",
        label=label,
        score=round(proxy_score, 3),
        explanation=f"{facts} fact(s) retrieved; answer length={len(answer)}.",
        kind="heuristic",
    )


def _build_qa_baseline_examples():
    """Return the canonical qa-baseline DatasetExamples."""
    from brain.eval.datasets import DatasetExample

    return [
        DatasetExample(
            input={"query": "What is Project Alpha about?"},
            output={
                "expected": "Project Alpha is an API redesign to migrate from REST to GraphQL."
            },
            metadata={"domain": "projects", "difficulty": "easy"},
        ),
        DatasetExample(
            input={"query": "What GraphQL server was chosen for Project Alpha?"},
            output={"expected": "Apollo Server."},
            metadata={"domain": "decisions", "difficulty": "easy"},
        ),
        DatasetExample(
            input={"query": "What was the severity of the auth timeout incident?"},
            output={"expected": "SEV-2."},
            metadata={"domain": "incidents", "difficulty": "easy"},
        ),
        DatasetExample(
            input={"query": "What caused the auth timeout spike in February 2026?"},
            output={
                "expected": "Cache invalidation and DB connection saturation after release 2026.02.12-rc1."  # noqa: E501
            },
            metadata={"domain": "incidents", "difficulty": "medium"},
        ),
        DatasetExample(
            input={"query": "What open loops exist in Project Alpha?"},
            output={
                "expected": "Security team review of auth architecture and capacity planning from DevOps."  # noqa: E501
            },
            metadata={"domain": "open_loops", "difficulty": "medium"},
        ),
    ]
