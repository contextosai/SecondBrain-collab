"""Phase 3 tests — Datasets and Experiments.

Covers:
1.  DatasetExample fields and from_dict round-trip
2.  Dataset.create() saves JSONL and returns correct version
3.  Dataset versioning auto-increments
4.  Dataset.load() round-trip: all examples preserved
5.  Dataset.load_latest() returns highest version
6.  Dataset.load() raises FileNotFoundError for missing dataset
7.  list_datasets() returns summary dicts
8.  Dataset name validation rejects invalid chars
9.  JSONL header line is written and re-read correctly
10. ExperimentRun has required fields
11. run_experiment() produces correct per-example results
12. run_experiment() aggregates mean scores correctly
13. run_experiment() handles task exceptions gracefully (error field)
14. run_experiment() handles evaluator exceptions gracefully
15. ExperimentRun.save() + ExperimentRun.load() round-trip
16. list_experiments() returns summary dicts
17. compare_experiments() computes correct delta and winner
18. compare_experiments() tie case
19. experiment_cmds module imports cleanly
20. dataset_app and experiment_app registered in CLI
"""

from __future__ import annotations

import json

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _tmp_roots(tmp_path):
    ds_root = tmp_path / "datasets"
    exp_root = tmp_path / "experiments"
    ds_root.mkdir()
    exp_root.mkdir()
    return ds_root, exp_root


def _make_examples(n=3):
    from brain.eval.datasets import DatasetExample

    return [
        DatasetExample(
            input={"query": f"Q{i}"},
            output={"expected": f"A{i}"},
            metadata={"idx": i},
        )
        for i in range(n)
    ]


# ---------------------------------------------------------------------------
# 1. DatasetExample
# ---------------------------------------------------------------------------


def test_dataset_example_fields():
    from brain.eval.datasets import DatasetExample

    ex = DatasetExample(
        input={"query": "hello"},
        output={"expected": "world"},
        metadata={"domain": "test"},
    )
    assert ex.input == {"query": "hello"}
    assert ex.output == {"expected": "world"}
    assert ex.metadata == {"domain": "test"}


def test_dataset_example_from_dict_round_trip():
    from brain.eval.datasets import DatasetExample

    d = {"input": {"q": "1"}, "output": {"a": "2"}, "metadata": {"x": 9}}
    ex = DatasetExample.from_dict(d)
    assert ex.to_dict() == d


# ---------------------------------------------------------------------------
# 2-3. Dataset.create + versioning
# ---------------------------------------------------------------------------


def test_dataset_create_saves_jsonl(tmp_path):
    from brain.eval.datasets import Dataset

    ds_root, _ = _tmp_roots(tmp_path)
    ds = Dataset.create("my-ds", _make_examples(2), description="test", root=ds_root)
    assert ds.version == 1
    assert len(ds) == 2
    assert ds.jsonl_path(ds_root).exists()


def test_dataset_versioning_auto_increments(tmp_path):
    from brain.eval.datasets import Dataset

    ds_root, _ = _tmp_roots(tmp_path)
    ds1 = Dataset.create("versioned", _make_examples(1), root=ds_root)
    ds2 = Dataset.create("versioned", _make_examples(2), root=ds_root)
    ds3 = Dataset.create("versioned", _make_examples(3), root=ds_root)
    assert ds1.version == 1
    assert ds2.version == 2
    assert ds3.version == 3


# ---------------------------------------------------------------------------
# 4. Dataset.load round-trip
# ---------------------------------------------------------------------------


def test_dataset_load_round_trip(tmp_path):
    from brain.eval.datasets import Dataset

    ds_root, _ = _tmp_roots(tmp_path)
    examples = _make_examples(4)
    Dataset.create("round-trip", examples, description="RT test", root=ds_root)

    loaded = Dataset.load("round-trip", 1, ds_root)
    assert loaded.name == "round-trip"
    assert loaded.version == 1
    assert loaded.description == "RT test"
    assert len(loaded) == 4
    for orig, got in zip(examples, loaded.examples):
        assert orig.input == got.input
        assert orig.output == got.output
        assert orig.metadata == got.metadata


# ---------------------------------------------------------------------------
# 5. load_latest
# ---------------------------------------------------------------------------


def test_dataset_load_latest(tmp_path):
    from brain.eval.datasets import Dataset

    ds_root, _ = _tmp_roots(tmp_path)
    Dataset.create("latest-test", _make_examples(1), root=ds_root)
    Dataset.create("latest-test", _make_examples(2), root=ds_root)
    loaded = Dataset.load_latest("latest-test", ds_root)
    assert loaded.version == 2
    assert len(loaded) == 2


# ---------------------------------------------------------------------------
# 6. FileNotFoundError for missing
# ---------------------------------------------------------------------------


def test_dataset_load_missing_raises(tmp_path):
    import pytest

    from brain.eval.datasets import Dataset

    ds_root, _ = _tmp_roots(tmp_path)
    with pytest.raises(FileNotFoundError):
        Dataset.load("nonexistent", 1, ds_root)


# ---------------------------------------------------------------------------
# 7. list_datasets
# ---------------------------------------------------------------------------


def test_list_datasets(tmp_path):
    from brain.eval.datasets import Dataset, list_datasets

    ds_root, _ = _tmp_roots(tmp_path)
    Dataset.create("ds-a", _make_examples(2), root=ds_root)
    Dataset.create("ds-b", _make_examples(3), root=ds_root)
    Dataset.create("ds-a", _make_examples(1), root=ds_root)

    rows = list_datasets(ds_root)
    names = [(r["name"], r["version"]) for r in rows]
    assert ("ds-a", 1) in names
    assert ("ds-a", 2) in names
    assert ("ds-b", 1) in names


# ---------------------------------------------------------------------------
# 8. Name validation
# ---------------------------------------------------------------------------


def test_dataset_invalid_name_raises(tmp_path):
    import pytest

    from brain.eval.datasets import Dataset

    ds_root, _ = _tmp_roots(tmp_path)
    with pytest.raises(ValueError):
        Dataset.create("bad name!", _make_examples(1), root=ds_root)


# ---------------------------------------------------------------------------
# 9. JSONL header
# ---------------------------------------------------------------------------


def test_dataset_jsonl_header(tmp_path):
    from brain.eval.datasets import Dataset

    ds_root, _ = _tmp_roots(tmp_path)
    ds = Dataset.create("header-test", _make_examples(2), description="hdr", root=ds_root)
    path = ds.jsonl_path(ds_root)
    first_line = json.loads(path.read_text().splitlines()[0])
    assert first_line["__header__"] is True
    assert first_line["name"] == "header-test"
    assert first_line["example_count"] == 2
    assert first_line["description"] == "hdr"


# ---------------------------------------------------------------------------
# 10. ExperimentRun fields
# ---------------------------------------------------------------------------


def test_experiment_run_fields():
    from brain.eval.experiments import ExperimentRun

    run = ExperimentRun(
        experiment_id="test-run",
        task_name="my-task",
        dataset_name="qa-baseline",
        dataset_version=1,
        timestamp="2026-01-01T00:00:00",
    )
    assert run.experiment_id == "test-run"
    assert run.aggregate == {}
    assert run.results == []
    assert run.metadata == {}


# ---------------------------------------------------------------------------
# 11. run_experiment produces correct results
# ---------------------------------------------------------------------------


def test_run_experiment_results(tmp_path):
    from brain.eval.datasets import Dataset
    from brain.eval.experiments import run_experiment
    from brain.eval.llm_eval import EvalScore

    ds_root, exp_root = _tmp_roots(tmp_path)
    ds = Dataset.create("exp-test", _make_examples(3), root=ds_root)

    def task(ex):
        return {"answer": ex.output["expected"]}

    def always_pass(example, actual):
        return EvalScore("pass_check", "pass", 1.0, "always passes", "heuristic")

    run = run_experiment(ds, task, [always_pass], task_name="test-run", root=exp_root)

    assert len(run.results) == 3
    for r in run.results:
        assert r.actual_output == {"answer": r.expected_output["expected"]}
        assert r.scores[0]["label"] == "pass"
        assert r.error == ""


# ---------------------------------------------------------------------------
# 12. run_experiment aggregates means
# ---------------------------------------------------------------------------


def test_run_experiment_aggregates_means(tmp_path):
    from brain.eval.datasets import Dataset
    from brain.eval.experiments import run_experiment
    from brain.eval.llm_eval import EvalScore

    ds_root, exp_root = _tmp_roots(tmp_path)
    ds = Dataset.create("agg-test", _make_examples(4), root=ds_root)

    scores_to_return = [1.0, 0.0, 1.0, 0.0]
    call_count = [0]

    def alternating_eval(example, actual):
        i = call_count[0] % len(scores_to_return)
        call_count[0] += 1
        s = scores_to_return[i]
        return EvalScore("alt", "ok" if s else "fail", s, "alternating", "heuristic")

    run = run_experiment(ds, lambda ex: {}, [alternating_eval], task_name="agg", root=exp_root)
    assert run.aggregate["alt"] == 0.5


# ---------------------------------------------------------------------------
# 13. Task exceptions recorded in error field
# ---------------------------------------------------------------------------


def test_run_experiment_handles_task_exceptions(tmp_path):
    from brain.eval.datasets import Dataset
    from brain.eval.experiments import run_experiment

    ds_root, exp_root = _tmp_roots(tmp_path)
    ds = Dataset.create("err-test", _make_examples(2), root=ds_root)

    def bad_task(ex):
        raise RuntimeError("simulated task failure")

    run = run_experiment(ds, bad_task, [], task_name="err", root=exp_root)
    assert all(r.error != "" for r in run.results)
    assert all("RuntimeError" in r.error for r in run.results)


# ---------------------------------------------------------------------------
# 14. Evaluator exceptions do not crash the run
# ---------------------------------------------------------------------------


def test_run_experiment_handles_evaluator_exceptions(tmp_path):
    from brain.eval.datasets import Dataset
    from brain.eval.experiments import run_experiment

    ds_root, exp_root = _tmp_roots(tmp_path)
    ds = Dataset.create("eval-err", _make_examples(2), root=ds_root)

    def exploding_eval(example, actual):
        raise ValueError("evaluator exploded")

    run = run_experiment(ds, lambda ex: {}, [exploding_eval], task_name="eval-err", root=exp_root)
    assert len(run.results) == 2
    for r in run.results:
        assert r.scores[0]["kind"] == "error"
        assert "evaluator exploded" in r.scores[0]["explanation"]


# ---------------------------------------------------------------------------
# 15. ExperimentRun save + load round-trip
# ---------------------------------------------------------------------------


def test_experiment_run_save_load(tmp_path):
    from brain.eval.datasets import Dataset
    from brain.eval.experiments import ExperimentRun, run_experiment
    from brain.eval.llm_eval import EvalScore

    ds_root, exp_root = _tmp_roots(tmp_path)
    ds = Dataset.create("save-test", _make_examples(2), root=ds_root)

    def task(ex):
        return {"answer": "x"}

    def ev(example, actual):
        return EvalScore("q", "ok", 0.8, "fine", "heuristic")

    run = run_experiment(ds, task, [ev], task_name="save-rt", root=exp_root)
    loaded = ExperimentRun.load(run.experiment_id, exp_root)

    assert loaded.experiment_id == run.experiment_id
    assert loaded.aggregate == run.aggregate
    assert len(loaded.results) == len(run.results)
    assert loaded.results[0].scores[0]["score"] == 0.8


# ---------------------------------------------------------------------------
# 16. list_experiments
# ---------------------------------------------------------------------------


def test_list_experiments(tmp_path):
    from brain.eval.datasets import Dataset
    from brain.eval.experiments import list_experiments, run_experiment

    ds_root, exp_root = _tmp_roots(tmp_path)
    ds = Dataset.create("list-test", _make_examples(2), root=ds_root)

    run_experiment(ds, lambda ex: {}, [], task_name="run-a", root=exp_root)
    run_experiment(ds, lambda ex: {}, [], task_name="run-b", root=exp_root)

    rows = list_experiments(exp_root)
    task_names = [r["task_name"] for r in rows]
    assert "run-a" in task_names
    assert "run-b" in task_names


# ---------------------------------------------------------------------------
# 17-18. compare_experiments
# ---------------------------------------------------------------------------


def test_compare_experiments_winner_b(tmp_path):
    from brain.eval.datasets import Dataset
    from brain.eval.experiments import compare_experiments, run_experiment
    from brain.eval.llm_eval import EvalScore

    ds_root, exp_root = _tmp_roots(tmp_path)
    ds = Dataset.create("cmp-test", _make_examples(2), root=ds_root)

    def low_score(ex, act):
        return EvalScore("q", "ok", 0.2, "", "heuristic")

    def high_score(ex, act):
        return EvalScore("q", "ok", 0.9, "", "heuristic")

    run_a = run_experiment(ds, lambda ex: {}, [low_score], task_name="baseline", root=exp_root)
    run_b = run_experiment(ds, lambda ex: {}, [high_score], task_name="candidate", root=exp_root)

    cmp = compare_experiments(run_a, run_b)
    assert cmp.winner == "run_b"
    assert cmp.delta["q"] > 0


def test_compare_experiments_tie(tmp_path):
    from brain.eval.datasets import Dataset
    from brain.eval.experiments import compare_experiments, run_experiment
    from brain.eval.llm_eval import EvalScore

    ds_root, exp_root = _tmp_roots(tmp_path)
    ds = Dataset.create("tie-test", _make_examples(2), root=ds_root)

    def same(ex, act):
        return EvalScore("q", "ok", 0.5, "", "heuristic")

    run_a = run_experiment(ds, lambda ex: {}, [same], task_name="tie-a", root=exp_root)
    run_b = run_experiment(ds, lambda ex: {}, [same], task_name="tie-b", root=exp_root)

    cmp = compare_experiments(run_a, run_b)
    assert cmp.winner == "tie"
    assert abs(cmp.delta["q"]) < 0.001


# ---------------------------------------------------------------------------
# 19. experiment_cmds imports cleanly
# ---------------------------------------------------------------------------


def test_experiment_cmds_imports():
    import importlib

    mod = importlib.import_module("brain.cli.experiment_cmds")
    assert callable(getattr(mod, "register_dataset", None))
    assert callable(getattr(mod, "register_experiment", None))


# ---------------------------------------------------------------------------
# 20. CLI registration
# ---------------------------------------------------------------------------


def test_cli_dataset_and_experiment_registered():
    from brain.cli import app

    group_names = {g.name for g in app.registered_groups}
    assert "dataset" in group_names
    assert "experiment" in group_names
