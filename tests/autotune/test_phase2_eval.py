"""Phase 2 smoke tests — LLM evaluators and scorecard eval_scores.

Verifies:
1.  EvalScore dataclass fields and frozen constraint
2.  evaluate_retrieval_quality — high_quality path
3.  evaluate_retrieval_quality — low_quality path
4.  evaluate_retrieval_quality — no_results path
5.  evaluate_retrieval_quality — accepts plain dicts (not just RelevantFact)
6.  evaluate_faithfulness — faithful path (stub LLM)
7.  evaluate_faithfulness — hallucinated path (stub LLM)
8.  evaluate_faithfulness — empty context guard
9.  evaluate_relevance — relevant path (stub LLM)
10. evaluate_relevance — irrelevant path (stub LLM)
11. LLMJudge wraps a plain callable
12. LLMJudge wraps a provider-like object (duck-typed)
13. Scorecard has eval_scores field
14. ScorecardBuilder aggregates eval events into eval_scores
15. to_markdown includes "## Eval Scores" section when scores are present
16. to_markdown omits eval section when no eval events exist
17. ask.py imports are valid (no import-time crash)
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

# ---------------------------------------------------------------------------
# 1. EvalScore dataclass
# ---------------------------------------------------------------------------


def test_eval_score_fields():
    from brain.eval.llm_eval import EvalScore

    score = EvalScore(
        name="faithfulness",
        label="faithful",
        score=1.0,
        explanation="All claims are grounded.",
        kind="llm",
    )
    assert score.name == "faithfulness"
    assert score.label == "faithful"
    assert score.score == 1.0
    assert score.explanation == "All claims are grounded."
    assert score.kind == "llm"


def test_eval_score_is_frozen():
    import pytest

    from brain.eval.llm_eval import EvalScore

    score = EvalScore("x", "y", 0.5, "z")
    with pytest.raises((AttributeError, TypeError)):
        score.score = 0.0  # type: ignore[misc]


# ---------------------------------------------------------------------------
# 2-5. evaluate_retrieval_quality
# ---------------------------------------------------------------------------


def test_retrieval_quality_high():
    from brain.context_packs.schema import RelevantFact
    from brain.eval.llm_eval import evaluate_retrieval_quality

    facts = [
        RelevantFact("Paris is the capital.", "geo.md", relevance_score=0.9),
        RelevantFact("France is in Europe.", "geo.md", relevance_score=0.8),
    ]
    score = evaluate_retrieval_quality("capital of France", facts)
    assert score.name == "retrieval_quality"
    assert score.label == "high_quality"
    assert score.score >= 0.5
    assert score.kind == "heuristic"
    assert score.explanation  # never empty


def test_retrieval_quality_low():
    from brain.context_packs.schema import RelevantFact
    from brain.eval.llm_eval import evaluate_retrieval_quality

    facts = [RelevantFact("Unrelated content.", "other.md", relevance_score=0.1)]
    score = evaluate_retrieval_quality("capital of France", facts)
    assert score.label == "low_quality"
    assert score.score < 0.5


def test_retrieval_quality_no_results():
    from brain.eval.llm_eval import evaluate_retrieval_quality

    score = evaluate_retrieval_quality("anything", [])
    assert score.label == "no_results"
    assert score.score == 0.0


def test_retrieval_quality_accepts_dicts():
    from brain.eval.llm_eval import evaluate_retrieval_quality

    facts = [
        {"content": "Rome is in Italy.", "source_anchor": "italy.md", "relevance_score": 0.6},
        {
            "content": "Italy has a Mediterranean coast.",
            "source_anchor": "italy.md",
            "relevance_score": 0.7,
        },
    ]
    score = evaluate_retrieval_quality("Italy geography", facts)
    assert score.label == "high_quality"
    assert 0.6 <= score.score <= 0.7


# ---------------------------------------------------------------------------
# 6-8. evaluate_faithfulness
# ---------------------------------------------------------------------------


def test_faithfulness_faithful():
    from brain.eval.llm_eval import evaluate_faithfulness

    def stub(prompt: str) -> str:
        return "faithful\nThe response is fully supported by the context."

    score = evaluate_faithfulness("Paris is the capital of France.", "Paris is the capital.", stub)
    assert score.label == "faithful"
    assert score.score == 1.0
    assert score.kind == "llm"
    assert score.explanation != ""


def test_faithfulness_hallucinated():
    from brain.eval.llm_eval import evaluate_faithfulness

    def stub(prompt: str) -> str:
        return "hallucinated\nThe response invents a fact not in the context."

    score = evaluate_faithfulness("Paris is the capital of France.", "Rome is the capital.", stub)
    assert score.label == "hallucinated"
    assert score.score == 0.0


def test_faithfulness_empty_context_skips():
    from brain.eval.llm_eval import evaluate_faithfulness

    score = evaluate_faithfulness("", "some answer", lambda p: "faithful\nOK")
    assert score.label == "skipped"
    assert score.kind == "error"


# ---------------------------------------------------------------------------
# 9-10. evaluate_relevance
# ---------------------------------------------------------------------------


def test_relevance_relevant():
    from brain.eval.llm_eval import evaluate_relevance

    score = evaluate_relevance(
        "What is Paris?",
        "Paris is the capital of France.",
        lambda p: "relevant\nDirectly answers the query.",
    )
    assert score.label == "relevant"
    assert score.score == 1.0


def test_relevance_irrelevant():
    from brain.eval.llm_eval import evaluate_relevance

    score = evaluate_relevance(
        "What is Paris?",
        "Python is a programming language.",
        lambda p: "irrelevant\nNo relation to the query.",
    )
    assert score.label == "irrelevant"
    assert score.score == 0.0


# ---------------------------------------------------------------------------
# 11-12. LLMJudge
# ---------------------------------------------------------------------------


def test_llm_judge_wraps_callable():
    from brain.eval.llm_eval import LLMJudge

    called_with = []

    def fn(prompt: str) -> str:
        called_with.append(prompt)
        return "faithful\nOK"

    judge = LLMJudge(fn)
    result = judge("test prompt")
    assert result == "faithful\nOK"
    assert called_with == ["test prompt"]


def test_llm_judge_wraps_provider():
    from brain.eval.llm_eval import LLMJudge
    from brain.providers.base import ProviderResult

    mock_provider = MagicMock()
    mock_provider.generate.return_value = ProviderResult(
        text="relevant\nMatches.", input_tokens=10, output_tokens=5
    )

    judge = LLMJudge(mock_provider)
    result = judge("my prompt")
    assert result == "relevant\nMatches."
    mock_provider.generate.assert_called_once()
    call_kwargs = mock_provider.generate.call_args
    assert call_kwargs.kwargs["messages"][0]["content"] == "my prompt"


# ---------------------------------------------------------------------------
# 13-16. Scorecard + ScorecardBuilder
# ---------------------------------------------------------------------------


def test_scorecard_has_eval_scores_field():
    from brain.eval.scorecard import Scorecard

    sc = Scorecard(total_events=10, event_type_counts={}, failure_rate=0.0)
    assert hasattr(sc, "eval_scores")
    assert isinstance(sc.eval_scores, dict)
    assert hasattr(sc, "recursive_budget_block_rate")
    assert hasattr(sc, "recursive_budget_block_count")


def test_scorecard_builder_aggregates_eval_events():
    from brain.eval.scorecard import ScorecardBuilder

    mock_log = MagicMock()
    mock_log.get_recent_events.return_value = [
        {
            "event_type": "eval.faithfulness",
            "status": "completed",
            "outputs_json": json.dumps({"score": 1.0, "label": "faithful"}),
        },
        {
            "event_type": "eval.faithfulness",
            "status": "completed",
            "outputs_json": json.dumps({"score": 0.0, "label": "hallucinated"}),
        },
        {
            "event_type": "eval.retrieval_quality",
            "status": "completed",
            "outputs_json": json.dumps({"score": 0.8, "label": "high_quality"}),
        },
        {
            "event_type": "answer",
            "status": "completed",
            "outputs_json": json.dumps({"answer": "hello"}),
        },
        {
            "event_type": "trace.persisted",
            "status": "completed",
            "outputs_json": json.dumps(
                {
                    "trace_id": "trace_budget_1",
                    "status": "blocked",
                    "recursive_budget_block_count": 1,
                    "has_recursive_budget_block": True,
                }
            ),
        },
    ]

    builder = ScorecardBuilder(mock_log)
    sc = builder.build()

    assert "faithfulness" in sc.eval_scores
    assert sc.eval_scores["faithfulness"] == 0.5  # mean of 1.0 and 0.0
    assert "retrieval_quality" in sc.eval_scores
    assert sc.eval_scores["retrieval_quality"] == 0.8
    assert sc.recursive_budget_block_count == 1
    assert sc.recursive_budget_block_rate == 0.2


def test_scorecard_markdown_includes_eval_section(tmp_path):
    from brain.eval.scorecard import Scorecard, ScorecardBuilder

    sc = Scorecard(
        total_events=5,
        event_type_counts={"answer": 5},
        failure_rate=0.0,
        recursive_budget_block_rate=0.2,
        recursive_budget_block_count=1,
        eval_scores={"faithfulness": 0.83, "retrieval_quality": 0.75},
    )
    builder = ScorecardBuilder(MagicMock())
    out = tmp_path / "scorecard.md"
    builder.to_markdown(sc, out)

    content = out.read_text()
    assert "## Eval Scores" in content
    assert "Recursive budget blocks" in content
    assert "`1` (`20.00%`)" in content
    assert "faithfulness" in content
    assert "0.83" in content
    assert "retrieval_quality" in content


def test_scorecard_markdown_omits_eval_section_when_empty(tmp_path):
    from brain.eval.scorecard import Scorecard, ScorecardBuilder

    sc = Scorecard(
        total_events=3,
        event_type_counts={"ingest": 3},
        failure_rate=0.0,
        recursive_budget_block_rate=0.0,
        recursive_budget_block_count=0,
        eval_scores={},
    )
    builder = ScorecardBuilder(MagicMock())
    out = tmp_path / "scorecard_no_eval.md"
    builder.to_markdown(sc, out)

    content = out.read_text()
    assert "## Eval Scores" not in content


# ---------------------------------------------------------------------------
# 17. ask.py import validity
# ---------------------------------------------------------------------------


def test_ask_module_imports_cleanly():
    import importlib

    mod = importlib.import_module("brain.cli.ask")
    assert callable(getattr(mod, "register", None))
    assert callable(getattr(mod, "_eval_retrieval_background", None))
