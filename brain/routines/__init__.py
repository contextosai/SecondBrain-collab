"""Claude Code Routine templates for SecondBrain maintenance tasks.

Routines run on Anthropic-managed cloud infrastructure on a schedule,
API trigger, or GitHub event.  This module provides ready-to-use templates
that can be deployed via `/schedule` in the Claude Code CLI or at
https://claude.ai/code/routines.

Usage::

    from brain.routines import registry

    for tpl in registry.all():
        print(tpl.name, tpl.trigger_type)

    tpl = registry.get("daily-ingest-sweep")
    print(tpl.schedule_command())   # paste into Claude Code
"""

from .models import RoutineTemplate, TriggerType
from .registry import RoutineRegistry

registry = RoutineRegistry.load_defaults()

__all__ = ["RoutineTemplate", "TriggerType", "registry"]
