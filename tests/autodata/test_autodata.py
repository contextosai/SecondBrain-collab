"""Tests for the AutoData (Agentic Self-Instruct) module.

All tests use deterministic stub LLMProvider implementations — no network.
Coverage:
  • Rubric / contract validation (positive-only weights ≤ 7)
  • Acceptance gates
  • Refinement-feedback formatting
  • Full inner-loop on a fake source
  • Boltzmann sampler (deterministic with seeded RNG)
  • Meta-optimizer accept-iff-better
  • Store JSONL persistence
  • CLI registration
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any, Iterator

import pytest

from brain.autodata import (
    AcceptanceCriteria,
    AutoDataConfig,
    AutoDataLoop,
    AutoDataResult,
    HarnessVariant,
    MetaOptimizer,
    QAItem,
    Rubric,
    RubricCriterion,
    SolverScores,
)
from brain.autodata.contracts import (
    QualityVerifierReport,
    RoundRecord,
    SolverInvocation,
    result_to_dict,
    round_to_dict,
)
from brain.autodata.judge import score_solver_outputs
from brain.autodata.loop import evaluate_gates
from brain.autodata.meta import boltzmann_select
from brain.autodata.prompts import render_refinement_feedback
from brain.autodata.store import AutoDataStore
from brain.providers.base import LLMProvider, ProviderResult, StreamEvent

pytestmark = [pytest.mark.integration]


# ──────────────────────────────────────────────────────────────────────────────
# Deterministic stub provider


class _StubProvider(LLMProvider):
    """Minimal deterministic provider whose response is selected by
    inspecting the system prompt + user content via a routing function.
    """

    def __init__(self, route: "callable[[list[dict[str, Any]]], str]"):
        self._route = route
        self.calls = 0

    @property
    def name(self) -> str:
        return "stub"

    def generate(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
        response_schema: dict[str, Any] | None = None,
        thinking_budget_tokens: int = 0,
        **kwargs: Any,
    ) -> ProviderResult:
        self.calls += 1
        return ProviderResult(text=self._route(messages))

    def generate_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        timeout_s: int = 60,
    ) -> Iterator[StreamEvent]:
        result = self.generate(
            messages=messages, tools=tools, tool_choice=tool_choice, timeout_s=timeout_s
        )
        if result.text:
            yield StreamEvent(type="text_delta", text=result.text)
        yield StreamEvent(type="done")


def _system(messages: list[dict[str, Any]]) -> str:
    for m in messages:
        if m.get("role") == "system":
            return m.get("content", "")
    return ""


def _user(messages: list[dict[str, Any]]) -> str:
    for m in reversed(messages):
        if m.get("role") == "user":
            return m.get("content", "")
    return ""


# ──────────────────────────────────────────────────────────────────────────────
# Sample QA item (used by multiple tests)


def _sample_item() -> QAItem:
    return QAItem(
        question="Why does the algorithm converge in O(log n)?",
        context="Setup: a recurrence T(n)=T(n/2)+O(1) over a balanced search tree.",
        reference_answer="Each step halves the search space.",
        rubric=Rubric(
            criteria=[
                RubricCriterion(name="correctness", description="answers correctly", weight=5),
                RubricCriterion(name="reasoning", description="explains why", weight=3),
                RubricCriterion(name="evidence", description="references the recurrence", weight=2),
            ]
        ),
        question_type="reasoning",
        reasoning_skills=["recurrence", "log-bound"],
    )


# ──────────────────────────────────────────────────────────────────────────────
# Contracts


def test_rubric_rejects_negative_weights():
    with pytest.raises(Exception):
        RubricCriterion(name="x", description="y", weight=0)
    with pytest.raises(Exception):
        RubricCriterion(name="x", description="y", weight=-1)


def test_rubric_rejects_weight_above_7():
    with pytest.raises(Exception):
        RubricCriterion(name="x", description="y", weight=8)


def test_rubric_unique_names_required():
    with pytest.raises(Exception):
        Rubric(
            criteria=[
                RubricCriterion(name="a", description="x", weight=1),
                RubricCriterion(name="A", description="y", weight=2),
            ]
        )


def test_rubric_total_weight():
    r = Rubric(
        criteria=[
            RubricCriterion(name="a", description="x", weight=3),
            RubricCriterion(name="b", description="y", weight=4),
        ]
    )
    assert r.total_weight == 7


def test_acceptance_criteria_defaults_match_paper():
    c = AcceptanceCriteria()
    assert c.weak_avg_max == 0.65
    assert c.weak_max_cap == 0.75
    assert c.strong_avg_min == 0.60
    assert c.strong_avg_max == 0.95
    assert c.gap_min == 0.20


def test_acceptance_criteria_rejects_inverted_strong_bounds():
    with pytest.raises(Exception):
        AcceptanceCriteria(strong_avg_min=0.9, strong_avg_max=0.5)


def test_solver_scores_aggregates():
    s = SolverScores(
        invocations=[
            SolverInvocation(response="a", score=0.2),
            SolverInvocation(response="b", score=0.4),
            SolverInvocation(response="c", score=0.6),
        ]
    )
    assert pytest.approx(s.average) == 0.4
    assert s.maximum == 0.6
    assert s.minimum == 0.2
    assert s.has_zero is False
    assert s.n == 3


# ──────────────────────────────────────────────────────────────────────────────
# Acceptance gates


def _scores(values: list[float]) -> SolverScores:
    return SolverScores(invocations=[SolverInvocation(response="x", score=v) for v in values])


def test_evaluate_gates_paper_default_accept():
    weak = _scores([0.4, 0.5, 0.4])  # avg 0.43
    strong = _scores([0.8, 0.85, 0.75])  # avg 0.80, gap 0.37
    accepted, reasons = evaluate_gates(
        weak=weak, strong=strong, qv_passed=True, criteria=AcceptanceCriteria()
    )
    assert accepted, reasons
    assert reasons == []


def test_evaluate_gates_rejects_too_easy_for_weak():
    weak = _scores([0.8, 0.85, 0.9])
    strong = _scores([0.95, 0.95, 0.95])
    accepted, reasons = evaluate_gates(
        weak=weak, strong=strong, qv_passed=True, criteria=AcceptanceCriteria()
    )
    assert not accepted
    assert any("weak_avg" in r or "weak_max" in r for r in reasons)


def test_evaluate_gates_rejects_too_hard_for_strong():
    weak = _scores([0.1, 0.2, 0.0])
    strong = _scores([0.3, 0.2, 0.4])
    accepted, reasons = evaluate_gates(
        weak=weak, strong=strong, qv_passed=True, criteria=AcceptanceCriteria()
    )
    assert not accepted
    assert any("strong_avg" in r for r in reasons)


def test_evaluate_gates_rejects_insufficient_gap():
    weak = _scores([0.55, 0.55, 0.55])
    strong = _scores([0.65, 0.65, 0.65])  # gap 0.10 < 0.20
    accepted, reasons = evaluate_gates(
        weak=weak, strong=strong, qv_passed=True, criteria=AcceptanceCriteria()
    )
    assert not accepted
    assert any("gap" in r for r in reasons)


def test_evaluate_gates_qv_fail_blocks_acceptance():
    weak = _scores([0.4, 0.4, 0.4])
    strong = _scores([0.8, 0.8, 0.8])
    accepted, reasons = evaluate_gates(
        weak=weak, strong=strong, qv_passed=False, criteria=AcceptanceCriteria()
    )
    assert not accepted
    assert any("quality_verifier" in r for r in reasons)


# ──────────────────────────────────────────────────────────────────────────────
# Refinement feedback


def test_refinement_feedback_first_round():
    text = render_refinement_feedback(
        too_easy=[], failed_strong=[], failed_qv=[], rejected_questions=[]
    )
    assert "first round" in text.lower()


def test_refinement_feedback_categorizes():
    text = render_refinement_feedback(
        too_easy=["weak_avg=0.8 > 0.65"],
        failed_strong=["gap=0.10 < 0.20"],
        failed_qv=["context leak"],
        rejected_questions=["What is X?"],
    )
    assert "DIFFERENT angle" in text
    assert "weak_avg" in text
    assert "gap" in text
    assert "context leak" in text
    assert "What is X?" in text


# ──────────────────────────────────────────────────────────────────────────────
# Judge — fallback path


def test_judge_parses_well_formed_json():
    def route(messages):
        return json.dumps({"score": 0.42, "per_criterion": []})

    judged = score_solver_outputs(
        judge=_StubProvider(route),
        question="q",
        context="c",
        response="r",
        rubric=_sample_item().rubric,
    )
    assert judged.score == pytest.approx(0.42)


def test_judge_falls_back_on_unparseable():
    def route(messages):
        return "totally not json — sorry"

    judged = score_solver_outputs(
        judge=_StubProvider(route),
        question="q",
        context="c",
        response="some answer that's reasonably long",
        rubric=_sample_item().rubric,
    )
    # fallback returns 0.5 for non-empty, non-trivial responses
    assert 0.0 <= judged.score <= 1.0


def test_judge_aggregates_per_criterion_when_score_missing():
    def route(messages):
        return json.dumps(
            {
                "per_criterion": [
                    {"name": "correctness", "verdict": "pass", "weight": 5},
                    {"name": "reasoning", "verdict": "partial", "weight": 3},
                    {"name": "evidence", "verdict": "fail", "weight": 2},
                ]
            }
        )

    judged = score_solver_outputs(
        judge=_StubProvider(route),
        question="q",
        context="c",
        response="r",
        rubric=_sample_item().rubric,
    )
    # weighted: (5*1 + 3*0.5 + 2*0) / (5+3+2) = 6.5 / 10 = 0.65
    assert judged.score == pytest.approx(0.65)


# ──────────────────────────────────────────────────────────────────────────────
# Full inner loop on a fake source — accept on first round


def _make_routed_loop(*, accept: bool, seed: int = 0) -> AutoDataLoop:
    """Build a loop where solvers/challenger are routed deterministically.

    When ``accept`` is True, weak~0.40 and strong~0.80 → gap satisfied,
    QV passes. When False, weak/strong are tied → gap fails.
    """

    def route(messages):
        sys = _system(messages).lower()
        usr = _user(messages).lower()
        if "challenger" in sys:
            return json.dumps(
                {
                    "question": "Why does the recurrence yield O(log n)?",
                    "context": "T(n)=T(n/2)+O(1) on a balanced tree.",
                    "reference_answer": "Each level halves the input.",
                    "question_type": "reasoning",
                    "reasoning_skills": ["recurrence"],
                    "rubric": {
                        "criteria": [
                            {"name": "correctness", "description": "states log bound", "weight": 5},
                            {"name": "reasoning", "description": "explains halving", "weight": 3},
                            {
                                "name": "evidence",
                                "description": "cites the recurrence",
                                "weight": 2,
                            },
                        ]
                    },
                }
            )
        if "quality verifier" in sys:
            return json.dumps({"passed": True, "issues": [], "feedback": "ok"})
        if "judge" in sys:
            # Decide score based on which solver this judge call is scoring.
            # The user payload contains "Solver response:" + the actual text.
            if "thought:" in usr or "step by step" in usr:
                return json.dumps({"score": 0.80 if accept else 0.55})
            return json.dumps({"score": 0.40 if accept else 0.55})
        if "step by step" in sys:
            return "THOUGHT: ... ANSWER: log n via halving."
        # weak solver
        return "log n"

    stub = _StubProvider(route)
    cfg = AutoDataConfig(max_rounds=3, weak_invocations=2, strong_invocations=2)
    return AutoDataLoop.from_providers(
        challenger=stub, qv=stub, weak=stub, strong=stub, judge=stub, config=cfg
    )


def test_inner_loop_accepts_when_gap_ok():
    loop = _make_routed_loop(accept=True)
    res = loop.generate_for_source(source_text="paper text", source_id="paper-1", title="Paper 1")
    assert res.accepted, [r.reject_reasons for r in res.rounds]
    assert res.final_accepted_round == 1
    assert res.total_rounds == 1
    assert res.accepted_item is not None


def test_inner_loop_exhausts_when_gap_fails():
    loop = _make_routed_loop(accept=False)
    res = loop.generate_for_source(source_text="paper text", source_id="paper-2")
    assert not res.accepted
    assert res.total_rounds == 3
    assert all(
        "gap" in " ".join(r.reject_reasons) or "weak" in " ".join(r.reject_reasons)
        for r in res.rounds
    )


# ──────────────────────────────────────────────────────────────────────────────
# Round serialization


def test_round_to_dict_carries_essential_fields():
    record = RoundRecord(
        refinement_round=1,
        item=_sample_item(),
        qv=QualityVerifierReport(passed=True),
        weak=_scores([0.4, 0.4]),
        strong=_scores([0.8, 0.8]),
        accepted=True,
    )
    d = round_to_dict(record)
    assert d["refinement_round"] == 1
    assert d["weak_solver_avg"] == pytest.approx(0.4)
    assert d["strong_solver_avg"] == pytest.approx(0.8)
    assert d["gap"] == pytest.approx(0.4)
    assert d["accepted"] is True
    assert isinstance(d["rubric"], list) and len(d["rubric"]) == 3


def test_result_to_dict_round_trip_basic():
    res = AutoDataResult(source_id="p1", source_title="Paper 1")
    res.rounds.append(
        RoundRecord(
            refinement_round=1,
            item=_sample_item(),
            qv=QualityVerifierReport(passed=True),
            weak=_scores([0.4]),
            strong=_scores([0.8]),
            accepted=True,
        )
    )
    res.final_accepted_round = 1
    res.total_rounds = 1
    d = result_to_dict(res)
    assert d["source_id"] == "p1"
    assert d["final_accepted_round"] == 1
    assert len(d["rounds"]) == 1


# ──────────────────────────────────────────────────────────────────────────────
# Boltzmann sampler


def test_boltzmann_select_picks_high_score_at_low_temp():
    population = [
        HarnessVariant(variant_id="v0", tuning={}, score=0.10),
        HarnessVariant(variant_id="v1", tuning={}, score=0.90),
    ]
    rng = random.Random(42)
    counts = {"v0": 0, "v1": 0}
    for _ in range(200):
        pick = boltzmann_select(population, temperature=0.1, rng=rng)
        counts[pick.variant_id] += 1
    # At T=0.1 with score gap of 0.8, exp(8) dominates → v1 should be ~always picked.
    assert counts["v1"] >= 195, counts


def test_boltzmann_select_more_uniform_at_high_temp():
    population = [
        HarnessVariant(variant_id="v0", tuning={}, score=0.10),
        HarnessVariant(variant_id="v1", tuning={}, score=0.40),
    ]
    rng = random.Random(42)
    counts = {"v0": 0, "v1": 0}
    for _ in range(400):
        pick = boltzmann_select(population, temperature=10.0, rng=rng)
        counts[pick.variant_id] += 1
    # At T=10 the difference is exp(0.03) ~ 1.03 → roughly even
    assert 0.4 < counts["v0"] / 400 < 0.6, counts


# ──────────────────────────────────────────────────────────────────────────────
# Meta-optimizer


def test_meta_optimizer_accepts_only_strict_improvements():
    cfg = AutoDataConfig()
    seq = iter([0.10, 0.05, 0.20, 0.15, 0.30])  # baseline, m1, m2, m3, m4

    def evaluator(_v):
        return next(seq)

    opt = MetaOptimizer(base_config=cfg, evaluator=evaluator, seed=0)
    opt.run(iterations=4)
    # baseline 0.10; m1=0.05 reject; m2=0.20 accept; m3=0.15 reject; m4=0.30 accept
    accepted = [h for h in opt.history if h.get("action") == "evaluate" and h.get("accepted")]
    rejected = [
        h for h in opt.history if h.get("action") == "evaluate" and h.get("accepted") is False
    ]
    assert len(accepted) == 2
    assert len(rejected) == 2
    assert opt.best_variant().score == pytest.approx(0.30)


# ──────────────────────────────────────────────────────────────────────────────
# Persistence


def test_store_writes_jsonl_and_index(tmp_path: Path):
    store = AutoDataStore(tmp_path, run_id="run-1")
    res = AutoDataResult(source_id="p1", source_title="Paper 1")
    res.rounds.append(
        RoundRecord(
            refinement_round=1,
            item=_sample_item(),
            qv=QualityVerifierReport(passed=True),
            weak=_scores([0.4]),
            strong=_scores([0.8]),
            accepted=True,
        )
    )
    res.final_accepted_round = 1
    res.total_rounds = 1
    store.save_result(res)
    store.write_index([res])

    sources = store.sources_path.read_text(encoding="utf-8").strip().splitlines()
    accepted = store.accepted_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(sources) == 1
    assert len(accepted) == 1
    parsed = json.loads(accepted[0])
    assert parsed["source_id"] == "p1"
    assert parsed["question"].startswith("Why")

    index = json.loads(store.index_path.read_text(encoding="utf-8"))
    assert index["total_sources"] == 1
    assert index["accepted"] == 1
    assert index["acceptance_rate"] == 1.0


# ──────────────────────────────────────────────────────────────────────────────
# CLI registration smoke test


def test_cli_autodata_help_runs():
    """`sb autodata --help` must produce help text including the three commands."""

    from typer.testing import CliRunner

    from brain.cli import app

    runner = CliRunner()
    result = runner.invoke(app, ["autodata", "--help"])
    assert result.exit_code == 0, result.output
    assert "generate" in result.output
    assert "meta-optimize" in result.output
    assert "status" in result.output
