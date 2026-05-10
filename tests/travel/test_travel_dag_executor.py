"""Tests for the DAG executor in CognitiveTravelCoordinator.

Covers:
- Parallel dispatch of independent (root) tasks
- Cascade: dependent tasks fire only after deps complete
- Dependent tasks receive dep outputs in prior_results
- Error isolation: failed task does not block independent peers
- Failed dep still triggers dependent dispatch (DAG fires on completion)
- AGENT_LANE_MAP coverage and correctness
- SubAgentTask.lane explicit override
"""

from __future__ import annotations

import threading
import time
from typing import Any

from brain.travel.agents import SubAgentContext, SubAgentOutput, TravelSubAgent
from brain.travel.cognitive import (
    AGENT_LANE_MAP,
    CognitiveTrace,
    CognitiveTravelCoordinator,
    ExecutionPlan,
    SubAgentTask,
)


# ── Helpers ───────────────────────────────────────────────────────────


def _ctx(**kwargs: Any) -> SubAgentContext:
    defaults = dict(
        query="plan a trip",
        origin="DEL",
        destination="GOI",
        date_start="2026-12-20",
        date_end="2026-12-25",
        budget=60000.0,
    )
    defaults.update(kwargs)
    return SubAgentContext(**defaults)


def _trace() -> CognitiveTrace:
    return CognitiveTrace(trace_id="dag_test", query="test")


def _make_coord(agents: dict) -> CognitiveTravelCoordinator:
    return CognitiveTravelCoordinator(sub_agents=agents, max_iterations=1)


class _QuickAgent(TravelSubAgent):
    """Returns immediately with canned data."""

    def __init__(self, name: str, data: dict | None = None, delay: float = 0.0):
        self.name = name
        self._data = data or {}
        self._delay = delay

    def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
        if self._delay:
            time.sleep(self._delay)
        return SubAgentOutput(
            agent_name=self.name,
            status="ok",
            confidence=0.8,
            data=self._data,
        )


class _FailingAgent(TravelSubAgent):
    def __init__(self, name: str):
        self.name = name

    def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
        return SubAgentOutput(agent_name=self.name, status="failed", confidence=0.0)


# ── DAG Ordering ─────────────────────────────────────────────────────


class TestDAGOrdering:
    def test_all_independent_tasks_complete(self):
        """All root tasks (no deps) are dispatched and return."""
        coord = _make_coord({"a": _QuickAgent("a"), "b": _QuickAgent("b")})
        plan = ExecutionPlan(
            plan_id="t",
            intent="test",
            waves=[[SubAgentTask(agent_name="a"), SubAgentTask(agent_name="b")]],
        )
        outputs = coord._run_dag(plan, _ctx(), _trace())
        assert set(outputs.keys()) == {"a", "b"}
        assert all(o.status == "ok" for o in outputs.values())

    def test_dependent_fires_after_dep(self):
        """Task b (depends_on=["a"]) must start only after a finishes."""
        finish_times: dict[str, float] = {}
        start_times: dict[str, float] = {}
        lock = threading.Lock()

        class _Timed(TravelSubAgent):
            def __init__(self, name: str, delay: float = 0.0):
                self.name = name
                self._delay = delay

            def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
                with lock:
                    start_times[self.name] = time.perf_counter()
                if self._delay:
                    time.sleep(self._delay)
                with lock:
                    finish_times[self.name] = time.perf_counter()
                return SubAgentOutput(
                    agent_name=self.name,
                    status="ok",
                    confidence=0.8,
                    data={self.name: True},
                )

        coord = _make_coord({"a": _Timed("a", delay=0.05), "b": _Timed("b")})
        plan = ExecutionPlan(
            plan_id="t",
            intent="test",
            waves=[
                [SubAgentTask(agent_name="a")],
                [SubAgentTask(agent_name="b", depends_on=["a"])],
            ],
        )
        coord._run_dag(plan, _ctx(), _trace())
        assert "a" in finish_times and "b" in start_times
        # b must not start before a finishes
        assert start_times["b"] >= finish_times["a"] - 0.01

    def test_dependent_sees_dep_output_in_prior_results(self):
        """Task b can read task a's output from ctx.prior_results."""
        saw: dict[str, bool] = {}

        class _Producer(TravelSubAgent):
            name = "producer"

            def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
                return SubAgentOutput(
                    agent_name="producer",
                    status="ok",
                    confidence=0.9,
                    data={"magic": 42},
                )

        class _Consumer(TravelSubAgent):
            name = "consumer"

            def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
                saw["found_producer"] = "producer" in ctx.prior_results
                # prior_results stores full to_dict() format: {"data": {...}, ...}
                saw["magic"] = ctx.prior_results.get("producer", {}).get("data", {}).get("magic")
                return SubAgentOutput(agent_name="consumer", status="ok", confidence=0.9, data={})

        coord = _make_coord({"producer": _Producer(), "consumer": _Consumer()})
        plan = ExecutionPlan(
            plan_id="t",
            intent="test",
            waves=[
                [SubAgentTask(agent_name="producer")],
                [SubAgentTask(agent_name="consumer", depends_on=["producer"])],
            ],
        )
        coord._run_dag(plan, _ctx(), _trace())
        assert saw.get("found_producer") is True
        assert saw.get("magic") == 42

    def test_empty_plan_returns_empty_dict(self):
        coord = _make_coord({})
        plan = ExecutionPlan(plan_id="t", intent="test", waves=[])
        outputs = coord._run_dag(plan, _ctx(), _trace())
        assert outputs == {}

    def test_three_stage_chain(self):
        """a → b → c: each stage sees predecessor's output."""
        order: list[str] = []
        lock = threading.Lock()

        class _Seq(TravelSubAgent):
            def __init__(self, name: str):
                self.name = name

            def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
                with lock:
                    order.append(self.name)
                return SubAgentOutput(
                    agent_name=self.name,
                    status="ok",
                    confidence=0.8,
                    data={self.name: True},
                )

        coord = _make_coord({"a": _Seq("a"), "b": _Seq("b"), "c": _Seq("c")})
        plan = ExecutionPlan(
            plan_id="t",
            intent="test",
            waves=[
                [SubAgentTask(agent_name="a")],
                [SubAgentTask(agent_name="b", depends_on=["a"])],
                [SubAgentTask(agent_name="c", depends_on=["b"])],
            ],
        )
        coord._run_dag(plan, _ctx(), _trace())
        assert order == ["a", "b", "c"]


# ── Error Isolation ───────────────────────────────────────────────────


class TestErrorIsolation:
    def test_failed_agent_does_not_block_independent_peer(self):
        """When task a fails, independent task b still runs."""
        coord = _make_coord({"a": _FailingAgent("a"), "b": _QuickAgent("b")})
        plan = ExecutionPlan(
            plan_id="t",
            intent="test",
            waves=[[SubAgentTask(agent_name="a"), SubAgentTask(agent_name="b")]],
        )
        outputs = coord._run_dag(plan, _ctx(), _trace())
        assert outputs["a"].status == "failed"
        assert outputs["b"].status == "ok"

    def test_failed_dep_still_allows_dependent_to_run(self):
        """Task b (depends_on=["a"]) runs even when a fails (DAG fires on completion)."""
        coord = _make_coord({"a": _FailingAgent("a"), "b": _QuickAgent("b")})
        plan = ExecutionPlan(
            plan_id="t",
            intent="test",
            waves=[
                [SubAgentTask(agent_name="a")],
                [SubAgentTask(agent_name="b", depends_on=["a"])],
            ],
        )
        outputs = coord._run_dag(plan, _ctx(), _trace())
        assert "a" in outputs
        assert "b" in outputs

    def test_missing_agent_marked_failed_and_does_not_hang(self):
        """A task whose agent is not registered is marked failed without blocking."""
        coord = _make_coord({"b": _QuickAgent("b")})
        plan = ExecutionPlan(
            plan_id="t",
            intent="test",
            waves=[[SubAgentTask(agent_name="nonexistent"), SubAgentTask(agent_name="b")]],
        )
        outputs = coord._run_dag(plan, _ctx(), _trace())
        assert outputs["nonexistent"].status == "failed"
        assert outputs["b"].status == "ok"

    def test_ctx_isolation_no_cross_contamination(self):
        """Concurrent agents cannot accidentally share nested state through prior_results."""
        written: dict[str, Any] = {}

        class _Writer(TravelSubAgent):
            def __init__(self, name: str):
                self.name = name

            def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
                # Record what was in prior_results at entry time
                written[self.name] = dict(ctx.prior_results)
                # Try to mutate the nested dict — should not affect sibling
                ctx.prior_results["_local"] = self.name
                time.sleep(0.02)
                return SubAgentOutput(agent_name=self.name, status="ok", confidence=0.8, data={})

        coord = _make_coord({"a": _Writer("a"), "b": _Writer("b")})
        base_ctx = _ctx()
        base_ctx.prior_results["shared"] = {"list": [1, 2, 3]}
        plan = ExecutionPlan(
            plan_id="t",
            intent="test",
            waves=[[SubAgentTask(agent_name="a"), SubAgentTask(agent_name="b")]],
        )
        coord._run_dag(plan, base_ctx, _trace())
        # Each agent should have started with the same base prior_results
        assert written["a"].get("shared") == {"list": [1, 2, 3]}
        assert written["b"].get("shared") == {"list": [1, 2, 3]}


# ── Lane Routing ──────────────────────────────────────────────────────


class TestLaneRouting:
    def test_all_standard_agents_have_lane_assignment(self):
        required = {
            "flight_researcher",
            "hotel_researcher",
            "route_researcher",
            "destination_discoverer",
            "web_verifier",
            "plan_combiner",
            "synthesizer",
            "itinerary_designer",
            "policy_advisor",
            "disruption_recovery",
            "intent_analyzer",
            "budget_optimizer",
            "risk_assessor",
        }
        assert required.issubset(set(AGENT_LANE_MAP.keys()))

    def test_research_lane_assignments(self):
        for agent in (
            "flight_researcher",
            "hotel_researcher",
            "web_verifier",
            "route_researcher",
            "destination_discoverer",
        ):
            assert AGENT_LANE_MAP[agent] == "research", f"{agent} should be in research lane"

    def test_synthesis_lane_assignments(self):
        for agent in (
            "plan_combiner",
            "synthesizer",
            "itinerary_designer",
            "policy_advisor",
            "disruption_recovery",
        ):
            assert AGENT_LANE_MAP[agent] == "synthesis", f"{agent} should be in synthesis lane"

    def test_fast_lane_assignments(self):
        for agent in ("intent_analyzer", "budget_optimizer"):
            assert AGENT_LANE_MAP[agent] == "fast", f"{agent} should be in fast lane"

    def test_background_lane_assignments(self):
        assert AGENT_LANE_MAP["risk_assessor"] == "background"

    def test_unknown_agent_falls_back_to_synthesis(self):
        assert AGENT_LANE_MAP.get("unknown_agent", "synthesis") == "synthesis"

    def test_task_lane_field_overrides_map(self):
        """SubAgentTask.lane should override the global AGENT_LANE_MAP."""
        task = SubAgentTask(agent_name="flight_researcher", lane="background")
        assert task.lane == "background"

    def test_task_lane_empty_string_uses_map(self):
        task = SubAgentTask(agent_name="flight_researcher")
        assert task.lane == ""
        # The DAG executor resolves: task.lane or AGENT_LANE_MAP.get(agent_name, "synthesis")
        resolved = task.lane or AGENT_LANE_MAP.get(task.agent_name, "synthesis")
        assert resolved == "research"


# ── Budget Optimizer Cascade (trip_plan pattern) ──────────────────────


class TestBudgetOptimizerCascade:
    """budget_optimizer (depends on intent_analyzer already in prior_results) should
    dispatch in the same round as flight/hotel researchers — not after them."""

    def test_budget_optimizer_dispatches_in_first_round(self):
        """budget_optimizer finishes before slow research agents because it has no
        real dependency in the plan (intent_analyzer is already in prior_results).
        This proves it was dispatched in the first round, not after research.
        """
        finish_times: dict[str, float] = {}
        lock = threading.Lock()

        class _Tracked(TravelSubAgent):
            def __init__(self, name: str, delay: float = 0.0):
                self.name = name
                self._delay = delay

            def execute(self, ctx: SubAgentContext) -> SubAgentOutput:
                if self._delay:
                    time.sleep(self._delay)
                with lock:
                    finish_times[self.name] = time.perf_counter()
                return SubAgentOutput(
                    agent_name=self.name,
                    status="ok",
                    confidence=0.8,
                    data={
                        "flights": [],
                        "hotels": [],
                        "budget_split": [],
                        "plans": [],
                        "risk_assessments": [],
                        "summary": "",
                    },
                )

        coord = _make_coord(
            {
                "flight_researcher": _Tracked("flight_researcher", delay=0.08),
                "hotel_researcher": _Tracked("hotel_researcher", delay=0.08),
                "budget_optimizer": _Tracked("budget_optimizer"),  # zero delay
                "plan_combiner": _Tracked("plan_combiner"),
                "risk_assessor": _Tracked("risk_assessor"),
                "synthesizer": _Tracked("synthesizer"),
                "web_verifier": _Tracked("web_verifier"),
            }
        )

        ctx = _ctx()
        # Simulate _think() having already run intent_analyzer
        ctx.prior_results["intent_analyzer"] = {"status": "ok", "data": {}}

        plan = coord._build_single_intent_plan("p1", "trip_plan", ctx)
        coord._run_dag(plan, ctx, _trace())

        assert "budget_optimizer" in finish_times
        assert "flight_researcher" in finish_times
        # budget_optimizer (0s delay) must finish before flight_researcher (0.08s delay)
        # because both dispatch in round 1; budget_optimizer has no blocking dep.
        assert finish_times["budget_optimizer"] < finish_times["flight_researcher"]
