"""Registry — loads all RoutineTemplate definitions from templates/."""

from __future__ import annotations

from pathlib import Path

import yaml

from .models import GitHubConfig, RoutineTemplate, ScheduleConfig, TriggerType

_TEMPLATES_DIR = Path(__file__).parent / "templates"


class RoutineRegistry:
    def __init__(self, templates: list[RoutineTemplate]) -> None:
        self._by_name: dict[str, RoutineTemplate] = {t.name: t for t in templates}

    # ── factory ──────────────────────────────────────────────────────────────

    @classmethod
    def load_defaults(cls) -> "RoutineRegistry":
        templates: list[RoutineTemplate] = []
        for path in sorted(_TEMPLATES_DIR.glob("*.yaml")):
            try:
                data = yaml.safe_load(path.read_text(encoding="utf-8"))
                tpl = _parse(data)
                templates.append(tpl)
            except Exception as exc:
                import logging

                logging.getLogger(__name__).warning("Skipping %s: %s", path.name, exc)
        return cls(templates)

    # ── queries ───────────────────────────────────────────────────────────────

    def all(self) -> list[RoutineTemplate]:
        return list(self._by_name.values())

    def get(self, name: str) -> RoutineTemplate:
        key = name.lower().replace("_", "-")
        if key not in self._by_name:
            available = ", ".join(self._by_name)
            raise KeyError(f"Routine template {name!r} not found. Available: {available}")
        return self._by_name[key]

    def by_trigger(self, trigger_type: str) -> list[RoutineTemplate]:
        tt = TriggerType(trigger_type)
        return [t for t in self._by_name.values() if t.trigger_type == tt]


def _parse(data: dict) -> RoutineTemplate:
    trigger_raw = data.get("trigger", {})
    trigger_type = TriggerType(trigger_raw.get("type", "schedule"))

    schedule = None
    github = None

    if trigger_type == TriggerType.SCHEDULE:
        schedule = ScheduleConfig(
            cron=trigger_raw.get("cron", ""),
            description=trigger_raw.get("description", ""),
            one_off=trigger_raw.get("one_off", False),
        )
    elif trigger_type == TriggerType.GITHUB:
        schedule = None
        github = GitHubConfig(
            event=trigger_raw.get("event", "pull_request"),
            action=trigger_raw.get("action", "opened"),
            filter_description=trigger_raw.get("filter_description", ""),
        )

    return RoutineTemplate(
        name=data["name"],
        description=data["description"],
        trigger_type=trigger_type,
        schedule=schedule,
        github=github,
        prompt=data["prompt"].strip(),
        model=data.get("model", "claude-haiku-4-5-20251001"),
        mcp_servers=data.get("mcp_servers", ["secondbrain"]),
        tags=data.get("tags", []),
    )
