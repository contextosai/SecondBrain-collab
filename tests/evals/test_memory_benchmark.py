from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from brain.config import get_settings
from brain.eval import EvalStore
from brain.evals.memory import (
    MemoryBenchmarkCase,
    MemoryBenchmarkRunner,
    MemoryConversationTurn,
    SyntheticMemoryGenerator,
    answer_metrics,
    bleu1,
    download_memory_benchmark_datasets,
    infer_memory_benchmark_suite,
    list_memory_benchmark_datasets,
    load_cases,
    retrieval_metrics,
    token_f1,
)
from brain.memory import MemoryStore


def test_memory_metric_formulas() -> None:
    assert token_f1("Atlas launch", ["Atlas launch"]) == 1.0
    assert 0.0 < bleu1("Atlas", ["Atlas launch"]) < 1.0
    abstention = answer_metrics(
        actual_answer="unknown",
        expected_answers=[],
        retrieved_text="",
        gold_nuggets=[],
    )
    assert abstention["exact_match"] == 1.0
    assert abstention["f1"] == 1.0
    assert abstention["b1"] == 1.0
    assert abstention["j"] == 1.0

    metrics = retrieval_metrics(
        retrieved_ids=["a", "x"],
        retrieved_texts=["alpha", "noise"],
        gold_support_ids=["a", "b"],
        gold_nuggets=[],
        cutoff=2,
    )

    assert metrics["precision_at_k"] == 0.5
    assert metrics["recall_at_k"] == 0.5
    assert metrics["f1_at_k"] == 0.5
    assert metrics["retrieval_jaccard"] == pytest.approx(1 / 3)

    alias_metrics = retrieval_metrics(
        retrieved_ids=["ctx"],
        retrieved_texts=["The game was played at Levi's Stadium in Santa Clara."],
        gold_support_ids=[],
        gold_nuggets=["Levi's Stadium", "Santa Clara"],
        cutoff=1,
    )

    assert alias_metrics["precision_at_k"] == 1.0
    assert alias_metrics["recall_at_k"] == 1.0
    assert alias_metrics["f1_at_k"] == 1.0
    assert alias_metrics["retrieval_jaccard"] == 1.0


def test_synthetic_generator_is_deterministic(tmp_path) -> None:
    generator = SyntheticMemoryGenerator()
    first = generator.generate(style="beam", cases=3)
    second = generator.generate(style="beam", cases=3)

    assert first == second
    out = generator.write(style="beam", cases=3, out=tmp_path / "memory.json")
    assert out.exists()
    cases = load_cases("synthetic", out)
    assert len(cases) == 3
    assert cases[0].gold_support_ids
    assert cases[0].metadata["benchmark_key"] in cases[0].question

    longmem_out = generator.write(style="longmemeval", cases=6, out=tmp_path / "longmem.json")
    longmem_cases = load_cases("synthetic", longmem_out)
    abstention = next(case for case in longmem_cases if case.ability_type == "abstention")
    assert abstention.expected_answer == "unknown"
    assert abstention.gold_support_ids
    assert abstention.gold_nuggets == ["did not provide the requested retained answer"]


def test_public_shape_adapters_load_tiny_fixtures(tmp_path) -> None:
    locomo = tmp_path / "locomo.json"
    locomo.write_text(
        json.dumps(
            {
                "conversations": [
                    {
                        "conversation_id": "c1",
                        "messages": [{"id": "m1", "speaker": "user", "text": "Alice likes tea."}],
                    }
                ],
                "questions": [
                    {
                        "id": "q1",
                        "conversation_id": "c1",
                        "question": "What does Alice like?",
                        "answer": "tea",
                        "question_type": "single-hop",
                        "support_ids": ["m1"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    longmem = tmp_path / "longmem.jsonl"
    longmem.write_text(
        json.dumps(
            {
                "id": "l1",
                "question": "What is the preference?",
                "answer": "short updates",
                "type": "single-session-preference",
                "history": "The user prefers short updates.",
                "gold_nuggets": ["short updates"],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    beam = tmp_path / "beam.json"
    beam.write_text(
        json.dumps(
            [
                {
                    "id": "b1",
                    "question": "What persisted instruction matters?",
                    "answer": "use markdown",
                    "ability": "instruction_following",
                    "chat_size": "100K",
                    "turns": [{"turn_id": "bt1", "role": "user", "content": "Use markdown."}],
                    "rubric": ["use markdown"],
                }
            ]
        ),
        encoding="utf-8",
    )

    assert load_cases("locomo", locomo)[0].ability_type == "single_hop"
    assert load_cases("longmemeval", longmem)[0].ability_type == "single_session_preference"
    beam_case = load_cases("beam", beam)[0]
    assert beam_case.metadata["scale_bucket"] == "100K"
    assert beam_case.gold_nuggets == ["use markdown"]


def test_public_adapters_load_official_dataset_shapes(tmp_path) -> None:
    locomo = tmp_path / "official-locomo.json"
    locomo.write_text(
        json.dumps(
            [
                {
                    "sample_id": "sample_1",
                    "conversation": {
                        "speaker_a": "Alice",
                        "speaker_b": "Bob",
                        "session_1_date_time": "10:30 am on 7 May, 2023",
                        "session_1": [
                            {
                                "speaker": "Alice",
                                "dia_id": "D1:1",
                                "text": "I started drinking jasmine tea after lunch.",
                                "img_url": ["https://example.test/tea.jpg"],
                                "blip_caption": "a cup of tea",
                            }
                        ],
                    },
                    "qa": [
                        {
                            "question": "What did Alice drink after lunch?",
                            "answer": "jasmine tea",
                            "category": 1,
                            "evidence": ["D1:1"],
                        }
                    ],
                    "event_summary": {
                        "events_session_1": [
                            {
                                "summary": "Alice started drinking jasmine tea after lunch.",
                                "evidence": ["D1:1"],
                            }
                        ]
                    },
                }
            ]
        ),
        encoding="utf-8",
    )

    locomo_cases = load_cases("locomo", locomo)
    assert len(locomo_cases) == 2
    assert locomo_cases[0].case_id == "sample_1_qa_0"
    assert locomo_cases[0].gold_support_ids == ["sample_1_D1:1"]
    assert locomo_cases[0].conversation_turns[0].turn_id == "sample_1_D1:1"
    assert "7 May 2023" in locomo_cases[0].conversation_turns[0].as_history_line()
    assert locomo_cases[0].metadata["multimodal_skipped"] is True
    assert locomo_cases[1].task_type == "event_summary"
    assert locomo_cases[1].gold_support_ids == ["sample_1_D1:1"]

    longmem = tmp_path / "official-longmem.json"
    longmem.write_text(
        json.dumps(
            [
                {
                    "question_id": "lm_1",
                    "question_type": "knowledge-update",
                    "question": "What is the final office location?",
                    "answer": "North desk",
                    "question_date": "2024-10-01",
                    "haystack_session_ids": ["s1", "s2"],
                    "haystack_dates": ["2024-09-01", "2024-09-02"],
                    "haystack_sessions": [
                        [{"role": "user", "content": "The old office location was East desk."}],
                        [
                            {
                                "role": "assistant",
                                "content": "The final office location is North desk.",
                                "has_answer": True,
                            }
                        ],
                    ],
                    "answer_session_ids": ["s2"],
                },
                {
                    "question_id": "lm_2_abs",
                    "question_type": "single-session-user",
                    "question": "What city did the user name?",
                    "answer": "unknown",
                    "haystack_session_ids": ["s3"],
                    "haystack_sessions": [[{"role": "user", "content": "No city was named."}]],
                    "answer_session_ids": [],
                },
            ]
        ),
        encoding="utf-8",
    )

    longmem_cases = load_cases("longmemeval", longmem)
    assert longmem_cases[0].ability_type == "knowledge_update"
    assert longmem_cases[0].gold_support_ids == ["s2_turn_0"]
    assert longmem_cases[0].conversation_turns[1].session_id == "s2"
    assert longmem_cases[1].ability_type == "abstention"

    beam = tmp_path / "official-beam.json"
    beam.write_text(
        json.dumps(
            [
                {
                    "id": "beam_1",
                    "question": "Which instruction should persist?",
                    "answer": "Use markdown",
                    "ability_type": "instruction_following",
                    "scale_bucket": "1M",
                    "turns": [{"turn_id": "beam_t1", "role": "user", "content": "Use markdown"}],
                    "source_refs": ["beam_t1"],
                    "gold_nugget": "Use markdown",
                }
            ]
        ),
        encoding="utf-8",
    )
    beam_case = load_cases("beam", beam)[0]
    assert beam_case.gold_support_ids == ["beam_t1"]
    assert beam_case.gold_nuggets == ["Use markdown"]


def test_generic_adapter_loads_huggingface_parquet_qa_shapes(tmp_path) -> None:
    pytest.importorskip("pyarrow")  # pyarrow ships with the [local] extra
    import pyarrow as pa
    import pyarrow.parquet as pq

    squad = tmp_path / "squad.parquet"
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "id": "sq1",
                    "title": "Super Bowl 50",
                    "context": "The AFC champion Denver Broncos defeated the Carolina Panthers.",
                    "question": "Which NFL team represented the AFC at Super Bowl 50?",
                    "answers": {"text": ["Denver Broncos"], "answer_start": [17]},
                }
            ]
        ),
        squad,
    )

    squad_case = load_cases("synthetic", squad)[0]
    assert squad_case.case_id == "sq1"
    assert squad_case.expected_answer == "Denver Broncos"
    assert squad_case.conversation_turns[0].content.startswith("The AFC champion")

    hotpot = tmp_path / "hotpot.parquet"
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "id": "hp1",
                    "question": "Were Scott Derrickson and Ed Wood of the same nationality?",
                    "answer": "yes",
                    "type": "comparison",
                    "supporting_facts": {
                        "title": ["Scott Derrickson", "Ed Wood"],
                        "sent_id": [0, 0],
                    },
                    "context": {
                        "title": ["Scott Derrickson", "Ed Wood"],
                        "sentences": [
                            ["Scott Derrickson is an American director."],
                            ["Edward Davis Wood Jr. was an American filmmaker."],
                        ],
                    },
                }
            ]
        ),
        hotpot,
    )

    hotpot_case = load_cases("synthetic", hotpot)[0]
    assert hotpot_case.expected_answer == "yes"
    assert hotpot_case.ability_type == "comparison"
    assert [turn.metadata["title"] for turn in hotpot_case.conversation_turns] == [
        "Scott Derrickson",
        "Ed Wood",
    ]
    assert hotpot_case.gold_support_ids == ["hp1_context_0", "hp1_context_1"]


def test_beam_adapter_loads_official_chat_tree(tmp_path) -> None:
    conversation = tmp_path / "beam" / "100K" / "1"
    probes = conversation / "probing_questions"
    probes.mkdir(parents=True)
    (conversation / "chat.json").write_text(
        json.dumps(
            [
                {
                    "batch_number": 1,
                    "turns": [
                        [
                            {
                                "id": 28,
                                "role": "user",
                                "content": "The first sprint ends on March 29.",
                            }
                        ]
                    ],
                }
            ]
        ),
        encoding="utf-8",
    )
    (probes / "probing_questions.json").write_text(
        json.dumps(
            {
                "information_extraction": [
                    {
                        "question": "When does my first sprint end?",
                        "answer": "March 29",
                        "source_chat_ids": [28],
                        "rubric": ["March 29"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    beam_cases = load_cases("beam", tmp_path / "beam" / "100K")
    assert len(beam_cases) == 1
    assert beam_cases[0].conversation_turns[0].turn_id == "1_28"
    assert beam_cases[0].gold_support_ids == ["1_28"]
    assert beam_cases[0].metadata["scale_bucket"] == "100K"


def test_memory_benchmark_dataset_download_utils(tmp_path) -> None:
    catalog = list_memory_benchmark_datasets(include_large=True)
    assert {row["key"] for row in catalog} >= {"locomo", "longmemeval-s", "beam-100k"}

    def fake_fetch(url: str) -> bytes:
        if "git/trees" in url:
            return json.dumps(
                {
                    "tree": [
                        {"type": "blob", "path": "chats/100K/1/chat.json"},
                        {
                            "type": "blob",
                            "path": "chats/100K/1/probing_questions/probing_questions.json",
                        },
                        {"type": "blob", "path": "chats/500K/1/chat.json"},
                    ]
                }
            ).encode()
        if url.endswith("locomo10.json"):
            return b'[{"sample_id": "sample_1", "qa": []}]'
        if url.endswith("chat.json"):
            return b"[]"
        if url.endswith("probing_questions.json"):
            return b"{}"
        raise AssertionError(f"unexpected URL: {url}")

    locomo = download_memory_benchmark_datasets(
        suite="locomo",
        out_dir=tmp_path,
        fetcher=fake_fetch,
    )
    assert locomo[0].path == tmp_path / "locomo" / "locomo10.json"
    assert locomo[0].bytes_written > 0
    assert (tmp_path / "locomo" / "memory_benchmark_dataset_manifest.json").exists()

    beam = download_memory_benchmark_datasets(
        suite="beam",
        variant="beam-100k",
        out_dir=tmp_path,
        fetcher=fake_fetch,
    )
    assert beam[0].path == tmp_path / "beam" / "100K"
    assert sorted(path.name for path in beam[0].files) == [
        "chat.json",
        "probing_questions.json",
    ]
    assert not (tmp_path / "beam" / "100K" / "1" / "chat.pickle").exists()


def test_memory_benchmark_suite_inference_prefers_download_manifest(tmp_path) -> None:
    dataset_dir = tmp_path / "locomo"
    dataset_dir.mkdir()
    dataset_path = dataset_dir / "renamed.json"
    dataset_path.write_text("[]", encoding="utf-8")
    (dataset_dir / "memory_benchmark_dataset_manifest.json").write_text(
        json.dumps({"dataset": {"suite": "locomo"}}),
        encoding="utf-8",
    )

    assert infer_memory_benchmark_suite(dataset_path) == "locomo"
    assert infer_memory_benchmark_suite(tmp_path / "longmemeval_s_cleaned.json") == "longmemeval"


def test_memory_benchmark_runner_persists_and_uses_isolated_memory(test_env, tmp_path) -> None:
    _ = test_env
    settings = get_settings()
    fixture = SyntheticMemoryGenerator().write(
        style="longmemeval",
        cases=2,
        out=tmp_path / "synthetic.json",
    )
    cases = load_cases("synthetic", fixture)
    run = MemoryBenchmarkRunner(
        cases=cases,
        suite="synthetic",
        top_k_cutoffs=[10],
        eval_store=EvalStore(settings.paths.db_path),
    ).run()

    assert run.run_id.startswith("eval_")
    assert run.total == 2
    assert run.metrics["retrieval_by_k"]["10"]["f1_at_k"] > 0.0

    production_memory = MemoryStore(settings.paths.db_path)
    assert not production_memory.ltm_list(category="benchmark", status="active", limit=10)


def test_memory_benchmark_synthetic_longmem_scores_cleanly(test_env, tmp_path) -> None:
    _ = test_env
    fixture = SyntheticMemoryGenerator().write(
        style="longmemeval",
        cases=12,
        out=tmp_path / "synthetic-longmem.json",
    )
    run = MemoryBenchmarkRunner(
        cases=load_cases("synthetic", fixture),
        suite="synthetic",
        top_k_cutoffs=[10],
    ).run()

    assert run.total == 12
    assert run.metrics["primary_metric_value"] == 1.0
    assert run.failed == 0
    assert run.metrics["efficiency"]["compression_ratio"] <= 1.0
    assert run.metrics["efficiency"]["token_savings"] >= 0


def test_memory_benchmark_answerer_matches_normalized_context() -> None:
    case = MemoryBenchmarkCase(
        case_id="date_case",
        question="When did it happen?",
        expected_answer="7 May 2023",
        conversation_turns=[
            MemoryConversationTurn(
                turn_id="turn_1",
                role="user",
                content="It happened then.",
                ts="10:30 am on 7 May, 2023",
            )
        ],
    )
    runner = MemoryBenchmarkRunner(cases=[case])

    assert runner._answer(case, case.history_text()) == "7 May 2023"


def test_memory_benchmark_provider_answer_prompt_guides_temporal_reasoning() -> None:
    provider = _CaptureProvider("Final answer: Samsung Galaxy S22")
    case = MemoryBenchmarkCase(
        case_id="device_order",
        question="Which device did I get first, the Samsung Galaxy S22 or the Dell XPS 13?",
        expected_answer="hidden expected answer",
        ability_type="temporal_reasoning",
        conversation_turns=[],
    )
    context = (
        "user [time: 2023/03/15]: I pre-ordered the Dell XPS 13 on January 28th, "
        "and it arrived on February 25th.\n"
        "user [time: 2023/03/15]: I got a new Samsung Galaxy S22 on February 20th."
    )
    runner = MemoryBenchmarkRunner(
        cases=[case],
        judge_policy="provider",
        answer_provider=provider,
    )

    assert runner._answer(case, context) == "Samsung Galaxy S22"

    prompt = provider.messages[0][0]["content"]
    assert "expected answer is intentionally not provided" in prompt
    assert "resolve relative dates" in prompt
    assert "prefer actual event dates" in prompt
    assert "For yes/no comparison questions" in prompt
    assert "preserve qualifiers such as seated" in prompt
    assert "Return only the final answer" in prompt
    assert "hidden expected answer" not in prompt


def test_memory_benchmark_provider_judge_prefers_explicit_fail_label() -> None:
    provider = _CaptureProvider("FAIL: the answer does not pass because it chose the wrong event.")
    case = MemoryBenchmarkCase(
        case_id="judge_case",
        question="Which happened first?",
        expected_answer="the stand mixer malfunction",
        conversation_turns=[],
    )
    runner = MemoryBenchmarkRunner(
        cases=[case],
        judge_policy="provider",
        judge_provider=provider,
    )

    assert runner._judge(case, "the coffee maker purchase", "memory context") == 0.0


def test_memory_benchmark_provider_judge_cannot_pass_wrong_number() -> None:
    provider = _CaptureProvider("PASS: the answer is grounded in the context.")
    case = MemoryBenchmarkCase(
        case_id="numeric_case",
        question="How many people can the arena seat?",
        expected_answer="3,677 seated",
        conversation_turns=[],
    )
    runner = MemoryBenchmarkRunner(
        cases=[case],
        judge_policy="provider",
        judge_provider=provider,
    )

    assert runner._judge(case, "4,000", "capacity is 4,000 capacity (3,677 seated)") == 0.0


class _CaptureProvider:
    def __init__(self, text: str) -> None:
        self.text = text
        self.messages: list[list[dict[str, str]]] = []

    def generate(self, *, messages: list[dict[str, str]], tools: list[object]) -> SimpleNamespace:
        _ = tools
        self.messages.append(messages)
        return SimpleNamespace(text=self.text)
