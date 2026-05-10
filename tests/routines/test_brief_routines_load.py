"""The two new brief routine templates must load + validate."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.routines.models import TriggerType
from brain.routines.registry import RoutineRegistry


@pytest.fixture
def registry() -> RoutineRegistry:
    return RoutineRegistry.load_defaults()


def test_today_cognitive_brief_template_loads(registry: RoutineRegistry):
    template = registry.get("today-cognitive-brief")
    assert template.trigger_type == TriggerType.SCHEDULE
    assert template.schedule is not None
    assert template.schedule.cron == "0 6 * * *"
    assert "secondbrain" in (template.mcp_servers or [])
    assert "sb today --json --write-vault" in template.prompt


def test_week_synthesis_template_loads(registry: RoutineRegistry):
    template = registry.get("week-synthesis")
    assert template.trigger_type == TriggerType.SCHEDULE
    assert template.schedule is not None
    assert template.schedule.cron == "0 6 * * 0"
    assert "sb week --json --write-vault" in template.prompt


def test_template_files_exist_on_disk():
    base = Path(__file__).resolve().parents[2] / "brain" / "routines" / "templates"
    assert (base / "today-cognitive-brief.yaml").exists()
    assert (base / "week-synthesis.yaml").exists()
