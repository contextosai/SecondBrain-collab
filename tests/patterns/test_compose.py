"""Tests for brain.patterns.compose — PatternChain and PatternRouter."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from brain.patterns.base import BasePattern, PatternResult, Step
from brain.patterns.compose import PatternChain, PatternRouter


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ok_pattern(answer: str, steps: int = 1, extra_meta: dict | None = None) -> BasePattern:
    """Return a pattern that always succeeds with *answer*."""
    p = MagicMock(spec=BasePattern)
    p.run.return_value = PatternResult(
        answer=answer,
        steps=[Step(index=i) for i in range(steps)],
        iterations=steps,
        ok=True,
        metadata=extra_meta or {},
    )
    return p


def _fail_pattern(error: str = "oops") -> BasePattern:
    p = MagicMock(spec=BasePattern)
    p.run.return_value = PatternResult(answer="", ok=False, error=error)
    return p


def _raise_pattern(exc: Exception | None = None) -> BasePattern:
    p = MagicMock(spec=BasePattern)
    p.run.side_effect = exc or RuntimeError("pattern exploded")
    return p


# ---------------------------------------------------------------------------
# PatternChain — construction
# ---------------------------------------------------------------------------


class TestPatternChainConstruction:
    def test_requires_at_least_one_pattern(self):
        with pytest.raises(ValueError, match="at least one"):
            PatternChain([])

    def test_single_pattern_chain(self):
        chain = PatternChain([_ok_pattern("hello")])
        result = chain.run("task")
        assert result.answer == "hello"
        assert result.ok is True


# ---------------------------------------------------------------------------
# PatternChain — happy path
# ---------------------------------------------------------------------------


class TestPatternChainRun:
    def test_two_patterns_pipe_output(self):
        p1 = _ok_pattern("intermediate answer")
        p2 = _ok_pattern("final answer")
        chain = PatternChain([p1, p2])
        result = chain.run("initial task")
        # p2 should receive p1's answer as its task
        p2.run.assert_called_once_with("intermediate answer")
        assert result.answer == "final answer"

    def test_three_patterns_all_run(self):
        p1 = _ok_pattern("step1")
        p2 = _ok_pattern("step2")
        p3 = _ok_pattern("step3")
        chain = PatternChain([p1, p2, p3])
        result = chain.run("start")
        assert result.answer == "step3"
        p1.run.assert_called_once()
        p2.run.assert_called_once_with("step1")
        p3.run.assert_called_once_with("step2")

    def test_chain_steps_metadata(self):
        chain = PatternChain([_ok_pattern("a"), _ok_pattern("b")])
        result = chain.run("task")
        chain_steps = result.metadata["chain_steps"]
        assert len(chain_steps) == 2
        assert chain_steps[0]["answer"] == "a"
        assert chain_steps[1]["answer"] == "b"

    def test_chain_length_in_metadata(self):
        chain = PatternChain([_ok_pattern("x"), _ok_pattern("y"), _ok_pattern("z")])
        result = chain.run("go")
        assert result.metadata["chain_length"] == 3

    def test_iterations_summed(self):
        chain = PatternChain([_ok_pattern("a", steps=2), _ok_pattern("b", steps=3)])
        result = chain.run("task")
        assert result.iterations == 5

    def test_steps_merged_with_offset_indices(self):
        p1 = _ok_pattern("a", steps=2)
        p2 = _ok_pattern("b", steps=2)
        chain = PatternChain([p1, p2])
        result = chain.run("task")
        indices = [s.index for s in result.steps]
        assert sorted(indices) == indices  # non-decreasing

    def test_ok_is_true_when_all_ok(self):
        chain = PatternChain([_ok_pattern("a"), _ok_pattern("b")])
        assert chain.run("t").ok is True

    def test_custom_transform_fn(self):
        p1 = _ok_pattern("raw result")
        p2 = _ok_pattern("processed")
        chain = PatternChain(
            [p1, p2],
            transform_fn=lambda r, i: f"SUMMARIZE: {r.answer}",
        )
        chain.run("initial")
        p2.run.assert_called_once_with("SUMMARIZE: raw result")


# ---------------------------------------------------------------------------
# PatternChain — failure handling
# ---------------------------------------------------------------------------


class TestPatternChainFailures:
    def test_stop_on_failure_default(self):
        p1 = _fail_pattern("step 1 error")
        p2 = _ok_pattern("should not run")
        chain = PatternChain([p1, p2])
        result = chain.run("task")
        assert result.ok is False
        p2.run.assert_not_called()

    def test_stop_on_failure_false_continues(self):
        p1 = _fail_pattern("error")
        p2 = _ok_pattern("still ran")
        chain = PatternChain([p1, p2], stop_on_failure=False)
        chain.run("task")
        p2.run.assert_called_once()

    def test_pattern_exception_stops_chain(self):
        p1 = _raise_pattern(RuntimeError("crash"))
        p2 = _ok_pattern("unreachable")
        chain = PatternChain([p1, p2])
        result = chain.run("task")
        assert result.ok is False
        assert "crash" in (result.error or "")
        p2.run.assert_not_called()

    def test_pattern_exception_stop_on_failure_false(self):
        p1 = _raise_pattern()
        p2 = _ok_pattern("runs anyway")
        chain = PatternChain([p1, p2], stop_on_failure=False)
        chain.run("task")
        p2.run.assert_called_once()

    def test_transform_fn_exception_uses_answer_fallback(self):
        p1 = _ok_pattern("raw")
        p2 = _ok_pattern("ok")

        def bad_transform(r, i):
            raise ValueError("transform crash")

        chain = PatternChain([p1, p2], transform_fn=bad_transform)
        chain.run("task")
        # Fallback: p2 receives p1's answer
        p2.run.assert_called_once_with("raw")


# ---------------------------------------------------------------------------
# PatternRouter — construction
# ---------------------------------------------------------------------------


class TestPatternRouterConstruction:
    def test_requires_at_least_one_route(self):
        with pytest.raises(ValueError, match="at least one"):
            PatternRouter(routes={}, route_fn=lambda t: "x")


# ---------------------------------------------------------------------------
# PatternRouter — routing
# ---------------------------------------------------------------------------


class TestPatternRouterRun:
    def test_routes_to_correct_pattern(self):
        p_sql = _ok_pattern("sql result")
        p_research = _ok_pattern("research result")
        router = PatternRouter(
            routes={"sql": p_sql, "research": p_research},
            route_fn=lambda t: "sql" if "SELECT" in t else "research",
        )
        result = router.run("SELECT * FROM events")
        assert result.answer == "sql result"
        p_sql.run.assert_called_once()
        p_research.run.assert_not_called()

    def test_metadata_contains_route(self):
        p = _ok_pattern("answer")
        router = PatternRouter(
            routes={"default": p},
            route_fn=lambda t: "default",
        )
        result = router.run("anything")
        assert result.metadata["route"] == "default"

    def test_metadata_contains_pattern_name(self):
        p = _ok_pattern("answer")
        router = PatternRouter(routes={"r": p}, route_fn=lambda t: "r")
        result = router.run("task")
        assert "pattern" in result.metadata

    def test_metadata_contains_available_routes(self):
        router = PatternRouter(
            routes={"a": _ok_pattern("x"), "b": _ok_pattern("y")},
            route_fn=lambda t: "a",
        )
        result = router.run("task")
        assert set(result.metadata["available_routes"]) == {"a", "b"}

    def test_unknown_route_without_default_returns_error(self):
        router = PatternRouter(
            routes={"sql": _ok_pattern("x")},
            route_fn=lambda t: "nonexistent",
        )
        result = router.run("task")
        assert result.ok is False
        assert "nonexistent" in (result.error or "")

    def test_unknown_route_with_default_falls_back(self):
        p_default = _ok_pattern("default answer")
        router = PatternRouter(
            routes={"sql": _ok_pattern("sql"), "research": p_default},
            route_fn=lambda t: "unknown_label",
            default="research",
        )
        result = router.run("task")
        assert result.answer == "default answer"

    def test_route_fn_exception_uses_default(self):
        p = _ok_pattern("fallback")
        router = PatternRouter(
            routes={"default": p},
            route_fn=lambda t: 1 / 0,  # raises
            default="default",
        )
        result = router.run("task")
        assert result.answer == "fallback"

    def test_route_fn_exception_no_default_returns_error(self):
        router = PatternRouter(
            routes={"sql": _ok_pattern("x")},
            route_fn=lambda t: 1 / 0,
        )
        result = router.run("task")
        assert result.ok is False

    def test_pattern_run_exception_returns_error(self):
        router = PatternRouter(
            routes={"r": _raise_pattern()},
            route_fn=lambda t: "r",
        )
        result = router.run("task")
        assert result.ok is False

    def test_original_metadata_preserved(self):
        p = _ok_pattern("x", extra_meta={"key": "value"})
        router = PatternRouter(routes={"r": p}, route_fn=lambda t: "r")
        result = router.run("task")
        assert result.metadata.get("key") == "value"
        assert "route" in result.metadata


# ---------------------------------------------------------------------------
# PatternChain + PatternRouter composed together
# ---------------------------------------------------------------------------


class TestComposed:
    def test_router_inside_chain(self):
        """Router as first step of a chain."""
        router = PatternRouter(
            routes={"q": _ok_pattern("retrieved context")},
            route_fn=lambda t: "q",
        )
        refiner = _ok_pattern("refined answer")
        chain = PatternChain([router, refiner])
        result = chain.run("task")
        assert result.answer == "refined answer"

    def test_chain_inside_router(self):
        """Chain as a route target."""
        inner_chain = PatternChain([_ok_pattern("chain answer")])
        router = PatternRouter(
            routes={"chain": inner_chain},
            route_fn=lambda t: "chain",
        )
        result = router.run("task")
        assert result.answer == "chain answer"
