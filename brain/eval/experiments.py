"""Experiment runner — evaluate task functions against versioned datasets.

Typical usage:

    from brain.eval.datasets import Dataset
    from brain.eval.experiments import run_experiment
    from brain.eval.llm_eval import evaluate_retrieval_quality

    dataset = Dataset.load_latest("qa-baseline")

    def my_task(example):
        # Run your pipeline and return the actual output
        return {"answer": ask_pipeline(example.input["query"])}

    run = run_experiment(
        dataset=dataset,
        task=my_task,
        evaluators=[evaluate_retrieval_quality_wrapper],
        task_name="ask-v1",
    )
    print(run.summary())

Results are persisted as JSON under vault/.experiments/.
"""

from __future__ import annotations

import json
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from brain.eval.datasets import Dataset, DatasetExample
from brain.eval.llm_eval import EvalScore


# ---------------------------------------------------------------------------
# Default storage location
# ---------------------------------------------------------------------------


def default_experiments_dir() -> Path:
    """Return vault/.experiments/, creating it if absent."""
    try:
        from brain.config import get_settings

        root = get_settings().paths.vault / ".experiments"
    except Exception:
        root = Path.cwd() / "vault" / ".experiments"
    root.mkdir(parents=True, exist_ok=True)
    return root


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass
class ExampleResult:
    """Outcome for a single dataset example."""

    example_index: int
    input: dict[str, Any]
    expected_output: dict[str, Any]
    actual_output: dict[str, Any]
    scores: list[dict[str, Any]]  # serialised EvalScore dicts
    error: str = ""  # non-empty if task raised


@dataclass
class ExperimentRun:
    """Complete record of one experiment execution."""

    experiment_id: str
    task_name: str
    dataset_name: str
    dataset_version: int
    timestamp: str
    results: list[ExampleResult] = field(default_factory=list)
    aggregate: dict[str, float] = field(default_factory=dict)
    """Mean score per evaluator name across all examples."""
    metadata: dict[str, Any] = field(default_factory=dict)

    # ------------------------------------------------------------------
    # Convenience
    # ------------------------------------------------------------------

    def summary(self) -> str:
        lines = [
            f"ExperimentRun: {self.experiment_id}",
            f"  task:    {self.task_name}",
            f"  dataset: {self.dataset_name} v{self.dataset_version}",
            f"  examples: {len(self.results)}",
        ]
        for name, mean in sorted(self.aggregate.items()):
            bar = "█" * round(mean * 10) + "░" * (10 - round(mean * 10))
            lines.append(f"  {name}: {mean:.2f} {bar}")
        return "\n".join(lines)

    def error_count(self) -> int:
        return sum(1 for r in self.results if r.error)

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def save(self, root: Path | None = None) -> Path:
        r = root or default_experiments_dir()
        r.mkdir(parents=True, exist_ok=True)
        path = r / f"{self.experiment_id}.json"
        path.write_text(
            json.dumps(_run_to_dict(self), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        return path

    @classmethod
    def load(cls, experiment_id: str, root: Path | None = None) -> "ExperimentRun":
        r = root or default_experiments_dir()
        path = r / f"{experiment_id}.json"
        if not path.exists():
            raise FileNotFoundError(f"Experiment not found: {path}")
        return _run_from_dict(json.loads(path.read_text(encoding="utf-8")))


# ---------------------------------------------------------------------------
# Core runner
# ---------------------------------------------------------------------------


def run_experiment(
    dataset: Dataset,
    task: Callable[[DatasetExample], dict[str, Any]],
    evaluators: list[Callable[..., EvalScore]] | None = None,
    *,
    task_name: str = "unnamed",
    root: Path | None = None,
    metadata: dict[str, Any] | None = None,
) -> ExperimentRun:
    """Run *task* over every example in *dataset*, score each output, persist results.

    Args:
        dataset:    Dataset to evaluate against.
        task:       Callable that receives a DatasetExample and returns a dict
                    of actual outputs.
        evaluators: List of callables with signature
                    ``(example: DatasetExample, actual: dict) -> EvalScore``.
                    May be empty — results will still be saved without scores.
        task_name:  Human-readable name for this experiment run.
        root:       Override for experiments storage directory.
        metadata:   Arbitrary key-value pairs stored with the run.

    Returns:
        Saved ExperimentRun with per-example results and aggregate scores.
    """
    evaluators = evaluators or []
    ts = datetime.now(timezone.utc)
    experiment_id = f"{task_name}_{ts.strftime('%Y%m%d_%H%M%S')}"

    results: list[ExampleResult] = []

    for idx, example in enumerate(dataset.examples):
        actual: dict[str, Any] = {}
        error = ""
        try:
            actual = task(example) or {}
        except Exception:
            error = traceback.format_exc(limit=5)

        scores: list[dict[str, Any]] = []
        for evaluator in evaluators:
            try:
                score: EvalScore = evaluator(example, actual)
                scores.append(
                    {
                        "name": score.name,
                        "label": score.label,
                        "score": score.score,
                        "explanation": score.explanation,
                        "kind": score.kind,
                    }
                )
            except Exception as exc:
                scores.append(
                    {
                        "name": getattr(evaluator, "__name__", "unknown"),
                        "label": "error",
                        "score": 0.0,
                        "explanation": f"Evaluator raised: {exc}",
                        "kind": "error",
                    }
                )

        results.append(
            ExampleResult(
                example_index=idx,
                input=example.input,
                expected_output=example.output,
                actual_output=actual,
                scores=scores,
                error=error,
            )
        )

    aggregate = _aggregate_scores(results)

    run = ExperimentRun(
        experiment_id=experiment_id,
        task_name=task_name,
        dataset_name=dataset.name,
        dataset_version=dataset.version,
        timestamp=ts.isoformat(),
        results=results,
        aggregate=aggregate,
        metadata=metadata or {},
    )
    run.save(root)
    return run


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------


@dataclass
class ComparisonResult:
    """Side-by-side delta between two experiment runs."""

    run_a_id: str
    run_b_id: str
    delta: dict[str, float]
    """Score delta per evaluator: positive = run_b improved over run_a."""
    winner: str
    """'run_a', 'run_b', or 'tie'"""

    def summary(self) -> str:
        lines = [f"Compare: {self.run_a_id}  →  {self.run_b_id}"]
        for name, d in sorted(self.delta.items()):
            arrow = "▲" if d > 0 else ("▼" if d < 0 else "─")
            lines.append(f"  {name}: {d:+.3f} {arrow}")
        lines.append(f"  winner: {self.winner}")
        return "\n".join(lines)


def compare_experiments(run_a: ExperimentRun, run_b: ExperimentRun) -> ComparisonResult:
    """Compare two runs — returns per-evaluator score deltas (b − a)."""
    all_names = set(run_a.aggregate) | set(run_b.aggregate)
    delta: dict[str, float] = {}
    for name in all_names:
        a = run_a.aggregate.get(name, 0.0)
        b = run_b.aggregate.get(name, 0.0)
        delta[name] = round(b - a, 4)

    total_delta = sum(delta.values())
    if total_delta > 0.001:
        winner = "run_b"
    elif total_delta < -0.001:
        winner = "run_a"
    else:
        winner = "tie"

    return ComparisonResult(
        run_a_id=run_a.experiment_id,
        run_b_id=run_b.experiment_id,
        delta=delta,
        winner=winner,
    )


# ---------------------------------------------------------------------------
# Registry helpers
# ---------------------------------------------------------------------------


def list_experiments(root: Path | None = None) -> list[dict[str, Any]]:
    """Return summary dicts for every saved experiment run."""
    r = root or default_experiments_dir()
    if not r.exists():
        return []
    runs = []
    for path in sorted(r.glob("*.json"), reverse=True):
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            runs.append(
                {
                    "experiment_id": d.get("experiment_id", path.stem),
                    "task_name": d.get("task_name", ""),
                    "dataset_name": d.get("dataset_name", ""),
                    "dataset_version": d.get("dataset_version", ""),
                    "timestamp": d.get("timestamp", ""),
                    "example_count": len(d.get("results", [])),
                    "aggregate": d.get("aggregate", {}),
                }
            )
        except Exception:
            pass
    return runs


# ---------------------------------------------------------------------------
# Serialisation helpers
# ---------------------------------------------------------------------------


def _aggregate_scores(results: list[ExampleResult]) -> dict[str, float]:
    from collections import defaultdict

    buckets: dict[str, list[float]] = defaultdict(list)
    for r in results:
        for s in r.scores:
            if s.get("kind") != "error" and s.get("score") is not None:
                buckets[s["name"]].append(float(s["score"]))
    return {name: round(sum(vals) / len(vals), 4) for name, vals in buckets.items() if vals}


def _run_to_dict(run: ExperimentRun) -> dict[str, Any]:
    return {
        "experiment_id": run.experiment_id,
        "task_name": run.task_name,
        "dataset_name": run.dataset_name,
        "dataset_version": run.dataset_version,
        "timestamp": run.timestamp,
        "aggregate": run.aggregate,
        "metadata": run.metadata,
        "results": [
            {
                "example_index": r.example_index,
                "input": r.input,
                "expected_output": r.expected_output,
                "actual_output": r.actual_output,
                "scores": r.scores,
                "error": r.error,
            }
            for r in run.results
        ],
    }


def _run_from_dict(d: dict[str, Any]) -> ExperimentRun:
    results = [
        ExampleResult(
            example_index=r["example_index"],
            input=r["input"],
            expected_output=r["expected_output"],
            actual_output=r["actual_output"],
            scores=r["scores"],
            error=r.get("error", ""),
        )
        for r in d.get("results", [])
    ]
    return ExperimentRun(
        experiment_id=d["experiment_id"],
        task_name=d.get("task_name", ""),
        dataset_name=d.get("dataset_name", ""),
        dataset_version=d.get("dataset_version", 1),
        timestamp=d.get("timestamp", ""),
        results=results,
        aggregate=d.get("aggregate", {}),
        metadata=d.get("metadata", {}),
    )
