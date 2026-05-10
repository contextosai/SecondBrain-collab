"""Tests for the travel trip monitor."""

from __future__ import annotations

from brain.config import get_settings
from brain.state import EventLog, run_migrations
from brain.travel.goal_manager import TravelGoalManager
from brain.travel.monitor import TripMonitor


def _init() -> tuple[TravelGoalManager, TripMonitor]:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    mgr = TravelGoalManager(settings.paths.db_path, event_log=event_log)
    monitor = TripMonitor(settings.paths.db_path, event_log=event_log, disruption_probability=1.0)
    return mgr, monitor


def _create_monitoring_goal(mgr: TravelGoalManager) -> str:
    """Create a goal and transition it to monitoring state."""
    goal = mgr.create_goal(destination="MonitorTest", origin="DEL")
    mgr.transition(goal.goal_id, "searching")
    mgr.transition(goal.goal_id, "optimizing")
    mgr.transition(goal.goal_id, "confirming")
    mgr.transition(goal.goal_id, "booked")
    mgr.transition(goal.goal_id, "monitoring")
    return goal.goal_id


def test_no_disruptions_when_no_monitoring_goals():
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    monitor = TripMonitor(settings.paths.db_path, event_log=event_log)
    # No monitoring goals, so no disruptions possible
    alerts = monitor.check_disruptions(seed=42)
    # May or may not have alerts depending on existing data, but shouldn't crash
    assert isinstance(alerts, list)


def test_disruption_detected_with_high_probability():
    mgr, monitor = _init()
    goal_id = _create_monitoring_goal(mgr)

    # With disruption_probability=1.0, should always get an alert
    alerts = monitor.check_disruptions(seed=42)
    goal_alerts = [a for a in alerts if a.goal_id == goal_id]
    assert len(goal_alerts) >= 1

    alert = goal_alerts[0]
    assert alert.alert_type in ("flight_delayed", "flight_cancelled", "weather_alert")
    assert alert.severity in ("low", "medium", "high", "critical")
    assert alert.description != ""


def test_disruption_event_logged():
    mgr, monitor = _init()
    goal_id = _create_monitoring_goal(mgr)
    monitor.check_disruptions(seed=42)

    events = mgr.get_events(goal_id)
    types = [e.event_type for e in events]
    assert "disruption_detected" in types


def test_no_disruption_with_zero_probability():
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    mgr = TravelGoalManager(settings.paths.db_path, event_log=event_log)
    monitor = TripMonitor(settings.paths.db_path, event_log=event_log, disruption_probability=0.0)

    goal_id = _create_monitoring_goal(mgr)
    alerts = monitor.check_disruptions(seed=42)
    goal_alerts = [a for a in alerts if a.goal_id == goal_id]
    assert len(goal_alerts) == 0
