from __future__ import annotations

import json

from brain.cli import app
from tests.memory.helpers import runner


def test_memory_benchmark_cli_generate_run_report(test_env, tmp_path) -> None:
    _ = test_env
    fixture = tmp_path / "memory-benchmark.json"

    generated = runner.invoke(
        app,
        [
            "memory",
            "benchmark",
            "generate",
            "--style",
            "locomo",
            "--cases",
            "2",
            "--out",
            str(fixture),
            "--json",
        ],
    )
    assert generated.exit_code == 0
    assert json.loads(generated.stdout)["path"] == str(fixture)

    run = runner.invoke(
        app,
        [
            "memory",
            "benchmark",
            "run",
            "--suite",
            "synthetic",
            "--dataset-path",
            str(fixture),
            "--top-k",
            "5,10",
            "--judge-policy",
            "deterministic",
            "--json",
        ],
    )
    assert run.exit_code == 0
    payload = json.loads(run.stdout)
    assert payload["suite"] == "memory.synthetic"
    assert payload["metrics"]["retrieval_by_k"]["10"]["f1_at_k"] > 0

    report = runner.invoke(
        app,
        [
            "memory",
            "benchmark",
            "report",
            "--run-id",
            payload["run_id"],
            "--json",
        ],
    )
    assert report.exit_code == 0
    report_payload = json.loads(report.stdout)
    assert report_payload["run_id"] == payload["run_id"]
    assert report_payload["suite"] == "memory.synthetic"


def test_memory_benchmark_cli_dataset_download(monkeypatch, tmp_path) -> None:
    import brain.cli.memory_benchmark_datasets as dataset_cli
    from brain.evals.memory.datasets import MemoryBenchmarkDatasetDownload

    target = tmp_path / "locomo" / "locomo10.json"

    def fake_download(**kwargs):
        assert kwargs["suite"] == "locomo"
        assert kwargs["out_dir"] == tmp_path
        return [
            MemoryBenchmarkDatasetDownload(
                key="locomo",
                suite="locomo",
                variant="locomo10",
                path=target,
                source_url="https://example.test/locomo10.json",
                files=(target,),
                bytes_written=2,
            )
        ]

    monkeypatch.setattr(dataset_cli, "download_memory_benchmark_datasets", fake_download)
    result = runner.invoke(
        app,
        [
            "memory",
            "benchmark",
            "datasets",
            "download",
            "--suite",
            "locomo",
            "--out",
            str(tmp_path),
            "--json",
        ],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["downloads"][0]["key"] == "locomo"
    assert payload["downloads"][0]["path"] == str(target)


def test_memory_benchmark_cli_run_auto_detects_downloaded_locomo(test_env, tmp_path) -> None:
    _ = test_env
    dataset_dir = tmp_path / "data" / "memory-benchmarks" / "locomo"
    dataset_dir.mkdir(parents=True)
    dataset_path = dataset_dir / "locomo10.json"
    dataset_path.write_text(
        json.dumps(
            [
                {
                    "sample_id": "sample_1",
                    "conversation": {
                        "session_1": [
                            {
                                "dia_id": "D1:1",
                                "speaker": "user",
                                "text": "The durable answer is Atlas.",
                            }
                        ]
                    },
                    "qa": [
                        {
                            "question": "What is the durable answer?",
                            "answer": "Atlas",
                            "evidence": ["D1:1"],
                            "category": 1,
                        }
                    ],
                }
            ]
        ),
        encoding="utf-8",
    )
    (dataset_dir / "memory_benchmark_dataset_manifest.json").write_text(
        json.dumps({"dataset": {"suite": "locomo"}}),
        encoding="utf-8",
    )

    run = runner.invoke(
        app,
        [
            "memory",
            "benchmark",
            "run",
            "--dataset-path",
            str(dataset_path),
            "--top-k",
            "5",
            "--json",
        ],
    )

    assert run.exit_code == 0
    payload = json.loads(run.stdout)
    assert payload["suite"] == "memory.locomo"
    assert payload["total"] == 1


def test_memory_benchmark_cli_locomo_namespaces_reused_dialogue_ids(test_env, tmp_path) -> None:
    _ = test_env
    dataset_dir = tmp_path / "data" / "memory-benchmarks" / "locomo"
    dataset_dir.mkdir(parents=True)
    dataset_path = dataset_dir / "locomo10.json"
    samples = []
    for sample_id in ("sample_a", "sample_b"):
        samples.append(
            {
                "sample_id": sample_id,
                "conversation": {
                    "session_1": [
                        {
                            "dia_id": "D1:1",
                            "speaker": "user",
                            "text": "The shared durable answer is Atlas.",
                        }
                    ]
                },
                "qa": [
                    {
                        "question": "What is the shared durable answer?",
                        "answer": "Atlas",
                        "evidence": ["D1:1"],
                        "category": 1,
                    }
                ],
            }
        )
    dataset_path.write_text(json.dumps(samples), encoding="utf-8")
    (dataset_dir / "memory_benchmark_dataset_manifest.json").write_text(
        json.dumps({"dataset": {"suite": "locomo"}}),
        encoding="utf-8",
    )

    run = runner.invoke(
        app,
        [
            "memory",
            "benchmark",
            "run",
            "--dataset-path",
            str(dataset_path),
            "--top-k",
            "5",
            "--json",
        ],
    )

    assert run.exit_code == 0
    payload = json.loads(run.stdout)
    case_ids = {case["case_id"]: case for case in payload["cases"]}
    assert any("bench_sample_a_D1:1" in item for item in case_ids["sample_a_qa_0"]["retrieved_ids"])
    assert any("bench_sample_b_D1:1" in item for item in case_ids["sample_b_qa_0"]["retrieved_ids"])
    assert all(
        item.startswith("bench_sample_a_") for item in case_ids["sample_a_qa_0"]["retrieved_ids"]
    )
    assert all(
        item.startswith("bench_sample_b_") for item in case_ids["sample_b_qa_0"]["retrieved_ids"]
    )
