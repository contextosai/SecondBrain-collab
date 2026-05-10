"""Tests for brain.evals.patterns — golden task runner."""

from __future__ import annotations

import pytest

from brain.evals.patterns.goldens import GOLDENS, GoldenTask
from brain.evals.patterns.runner import EvalResult, PatternEvalRunner, _grade


# ---------------------------------------------------------------------------
# Golden task definitions
# ---------------------------------------------------------------------------


class TestGoldenDefinitions:
    def test_goldens_non_empty(self):
        assert len(GOLDENS) >= 10

    def test_all_have_ids(self):
        ids = [g.id for g in GOLDENS]
        assert all(ids)
        assert len(ids) == len(set(ids)), "duplicate golden IDs"

    def test_patterns_are_known(self):
        known = {"react", "rag", "reflexion", "plan", "chain"}
        for g in GOLDENS:
            assert g.pattern in known, f"{g.id}: unknown pattern {g.pattern!r}"

    def test_corpus_provided_for_rag_and_chain(self):
        for g in GOLDENS:
            if g.pattern in ("rag", "chain"):
                assert g.corpus, f"{g.id}: RAG/chain golden must have corpus"

    def test_must_contain_lowercase(self):
        for g in GOLDENS:
            for kw in g.must_contain:
                assert kw == kw.lower(), f"{g.id}: must_contain keywords should be lowercase"

    def test_min_iterations_positive(self):
        for g in GOLDENS:
            assert g.min_iterations >= 1

    def test_chain_requires_min_iterations_2(self):
        for g in GOLDENS:
            if g.pattern == "chain":
                assert g.min_iterations >= 2, f"{g.id}: chain goldens should require ≥2 iterations"


# ---------------------------------------------------------------------------
# Grader
# ---------------------------------------------------------------------------


class TestGrader:
    def _mock_result(self, answer="", ok=True, iterations=1, error=""):
        class _R:
            pass

        r = _R()
        r.answer = answer
        r.ok = ok
        r.iterations = iterations
        r.error = error
        return r

    def test_pass_when_all_keywords_present(self):
        golden = GoldenTask(id="t1", pattern="react", task="q", must_contain=["oauth2"])
        result = self._mock_result(answer="The API uses OAuth2 authentication.")
        grade = _grade(result, golden)
        assert grade.ok
        assert grade.missing_keywords == []

    def test_fail_when_keyword_missing(self):
        golden = GoldenTask(id="t2", pattern="react", task="q", must_contain=["oauth2"])
        result = self._mock_result(answer="The API uses basic auth.")
        grade = _grade(result, golden)
        assert not grade.ok
        assert "oauth2" in grade.missing_keywords

    def test_fail_when_forbidden_keyword_present(self):
        golden = GoldenTask(id="t3", pattern="react", task="q", must_not_contain=["error"])
        result = self._mock_result(answer="There was an error in the system.")
        grade = _grade(result, golden)
        assert not grade.ok
        assert "error" in grade.forbidden_keywords

    def test_fail_when_result_not_ok(self):
        golden = GoldenTask(id="t4", pattern="react", task="q")
        result = self._mock_result(answer="Some answer", ok=False, error="timeout")
        grade = _grade(result, golden)
        assert not grade.ok
        assert grade.error == "timeout"

    def test_fail_when_iterations_below_minimum(self):
        golden = GoldenTask(id="t5", pattern="chain", task="q", min_iterations=2)
        result = self._mock_result(answer="Answer here", ok=True, iterations=1)
        grade = _grade(result, golden)
        assert not grade.ok

    def test_pass_when_iterations_meet_minimum(self):
        golden = GoldenTask(id="t6", pattern="chain", task="q", min_iterations=2)
        result = self._mock_result(answer="Answer here", ok=True, iterations=2)
        grade = _grade(result, golden)
        assert grade.ok

    def test_keyword_check_is_case_insensitive(self):
        golden = GoldenTask(id="t7", pattern="rag", task="q", must_contain=["oauth2"])
        result = self._mock_result(answer="OAUTH2 is used for auth.")
        grade = _grade(result, golden)
        assert grade.ok


# ---------------------------------------------------------------------------
# Runner — unit tests (mocked)
# ---------------------------------------------------------------------------


class TestPatternEvalRunner:
    def test_runner_init_local_provider(self):
        runner = PatternEvalRunner(provider_name="local")
        assert runner.provider_name == "local"

    def test_runner_custom_goldens(self):
        goldens = [GoldenTask(id="x1", pattern="react", task="Hello?", must_contain=[])]
        runner = PatternEvalRunner(goldens=goldens)
        assert len(runner.goldens) == 1

    def test_run_one_react_golden(self):
        runner = PatternEvalRunner(provider_name="local")
        golden = GoldenTask(id="x_react", pattern="react", task="What is 2+2?", must_contain=[])
        result = runner.run_one(golden)
        assert isinstance(result, EvalResult)
        assert result.id == "x_react"
        assert result.pattern == "react"
        # LocalEchoProvider always returns ok=True
        assert result.ok

    def test_run_one_rag_golden(self):
        runner = PatternEvalRunner(provider_name="local")
        golden = GoldenTask(
            id="x_rag",
            pattern="rag",
            task="What auth is used?",
            corpus=["The system uses OAuth2 for authentication."],
            must_contain=["oauth2"],
        )
        result = runner.run_one(golden)
        assert isinstance(result, EvalResult)
        assert result.iterations >= 1

    def test_run_one_reflexion_golden(self):
        runner = PatternEvalRunner(provider_name="local")
        golden = GoldenTask(
            id="x_reflexion", pattern="reflexion", task="Explain RAG", must_contain=[]
        )
        result = runner.run_one(golden)
        assert result.ok

    def test_run_one_plan_golden(self):
        runner = PatternEvalRunner(provider_name="local")
        golden = GoldenTask(id="x_plan", pattern="plan", task="Plan a project", must_contain=[])
        result = runner.run_one(golden)
        assert result.ok

    def test_run_one_chain_golden(self):
        runner = PatternEvalRunner(provider_name="local")
        golden = GoldenTask(
            id="x_chain",
            pattern="chain",
            task="Explain security",
            corpus=["The API uses OAuth2.", "JWT tokens expire after 1 hour."],
            must_contain=[],
            min_iterations=1,
        )
        result = runner.run_one(golden)
        assert result.ok

    def test_run_all_returns_list(self):
        runner = PatternEvalRunner(
            provider_name="local",
            goldens=[
                GoldenTask(id="a1", pattern="react", task="Hello?", must_contain=[]),
                GoldenTask(
                    id="a2", pattern="rag", task="Docs?", must_contain=[], corpus=["Some doc."]
                ),
            ],
        )
        results = runner.run_all()
        assert len(results) == 2
        assert {r.id for r in results} == {"a1", "a2"}

    def test_run_all_with_id_filter(self):
        runner = PatternEvalRunner(
            provider_name="local",
            goldens=[
                GoldenTask(id="b1", pattern="react", task="Q1", must_contain=[]),
                GoldenTask(id="b2", pattern="react", task="Q2", must_contain=[]),
                GoldenTask(id="b3", pattern="react", task="Q3", must_contain=[]),
            ],
        )
        results = runner.run_all(ids=["b1", "b3"])
        assert len(results) == 2
        assert {r.id for r in results} == {"b1", "b3"}

    def test_run_one_error_handling(self):
        runner = PatternEvalRunner(provider_name="local")
        # Pattern that doesn't exist → should return ok=False with error
        golden = GoldenTask(id="err", pattern="nonexistent_pattern", task="Q", must_contain=[])
        result = runner.run_one(golden)
        assert not result.ok
        assert result.error != ""

    def test_print_report_does_not_crash(self, capsys):
        runner = PatternEvalRunner(provider_name="local")
        results = [
            EvalResult(id="t1", pattern="react", task="Q", ok=True, answer="A", iterations=1),
            EvalResult(
                id="t2",
                pattern="rag",
                task="Q",
                ok=False,
                answer="",
                iterations=0,
                missing_keywords=["foo"],
            ),
        ]
        runner.print_report(results)
        out = capsys.readouterr().out
        assert "1/2" in out
        assert "PASS" in out
        assert "FAIL" in out


# ---------------------------------------------------------------------------
# Integration — run all built-in goldens with LocalEchoProvider
# ---------------------------------------------------------------------------


class TestBuiltinGoldens:
    """Smoke-test all built-in goldens with LocalEchoProvider.

    LocalEchoProvider always returns ok=True but may not satisfy keyword
    assertions — we verify structural properties (no crashes, correct types).
    """

    @pytest.fixture(scope="class")
    def all_results(self):
        runner = PatternEvalRunner(provider_name="local")
        return runner.run_all()

    def test_no_crashes(self, all_results):
        assert len(all_results) == len(GOLDENS)

    def test_all_results_have_ids(self, all_results):
        ids = [r.id for r in all_results]
        assert ids == [g.id for g in GOLDENS]

    def test_all_results_are_eval_result_instances(self, all_results):
        for r in all_results:
            assert isinstance(r, EvalResult)

    def test_all_results_have_answers(self, all_results):
        for r in all_results:
            # LocalEchoProvider returns something; even empty string is fine
            assert isinstance(r.answer, str)

    def test_iterations_positive(self, all_results):
        for r in all_results:
            if r.ok:
                assert r.iterations >= 1
