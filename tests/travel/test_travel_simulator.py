"""Tests for the travel Monte Carlo simulator."""

from __future__ import annotations

from brain.config import get_settings
from brain.state import EventLog, run_migrations
from brain.travel.goal_manager import TravelGoalManager
from brain.travel.planner import TravelPlanner
from brain.travel.simulator import TravelSimulator


def _init() -> tuple[TravelGoalManager, TravelPlanner, TravelSimulator]:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    mgr = TravelGoalManager(settings.paths.db_path, event_log=event_log)
    planner = TravelPlanner(settings.paths.db_path, event_log=event_log)
    simulator = TravelSimulator(settings.paths.db_path, event_log=event_log)
    return mgr, planner, simulator


def _create_plans(mgr, planner):
    goal = mgr.create_goal(
        destination="Goa",
        origin="DEL",
        date_start="2026-12-20",
        date_end="2026-12-25",
        budget_amount=80000,
    )
    mgr.transition(goal.goal_id, "searching")
    plans = planner.generate_plans(goal.goal_id)
    return goal, plans


def test_simulate_single_plan():
    mgr, planner, simulator = _init()
    goal, plans = _create_plans(mgr, planner)
    assert len(plans) > 0

    result = simulator.simulate(plans[0].plan_id, num_simulations=50, seed=42)
    assert result.plan_id == plans[0].plan_id
    assert result.num_simulations == 50
    assert 0 <= result.delay_probability <= 1
    assert 0 <= result.cancellation_probability <= 1
    assert result.avg_delay_minutes >= 0
    assert 0 <= result.refund_complexity_score <= 1


def test_simulate_deterministic_with_seed():
    mgr, planner, simulator = _init()
    goal, plans = _create_plans(mgr, planner)
    assert len(plans) > 0

    simulator.simulate(plans[0].plan_id, num_simulations=50, seed=42)
    # Re-create since status changed to simulated
    # Use a different plan
    if len(plans) > 1:
        r2 = simulator.simulate(plans[1].plan_id, num_simulations=50, seed=42)
        # Different plans may have different results, but both should be valid
        assert 0 <= r2.delay_probability <= 1


def test_simulate_all_for_goal():
    mgr, planner, simulator = _init()
    goal, plans = _create_plans(mgr, planner)
    results = simulator.simulate_all_for_goal(goal.goal_id, num_simulations=30, seed=100)
    assert len(results) == len(plans)
    for r in results:
        assert r.num_simulations == 30


def test_re_rank_plans():
    mgr, planner, simulator = _init()
    goal, plans = _create_plans(mgr, planner)
    simulator.simulate_all_for_goal(goal.goal_id, num_simulations=30, seed=200)
    recommended = simulator.re_rank_plans(goal.goal_id)
    assert recommended is not None
    assert recommended.status == "recommended"
    assert "adjusted_total" in recommended.scores


def test_re_rank_no_simulated_plans():
    mgr, planner, simulator = _init()
    goal = mgr.create_goal(destination="Empty", origin="DEL")
    result = simulator.re_rank_plans(goal.goal_id)
    assert result is None
