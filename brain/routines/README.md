# brain/routines

Claude Code Routine templates for SecondBrain maintenance tasks.

Routines run on Anthropic-managed cloud infrastructure. This module provides ready-to-use template definitions — prompts, trigger configs, and model selections — that can be deployed via `/schedule` in Claude Code or at [claude.ai/code/routines](https://claude.ai/code/routines).

## Templates

| Template | Trigger | When | Model |
|---|---|---|---|
| `daily-ingest-sweep` | Schedule | nightly 2am | Haiku |
| `open-loops-review` | Schedule | weekdays 8am | Haiku |
| `decision-quality-audit` | Schedule | Monday 9am | Haiku |
| `kb-link-health` | Schedule | Wednesday 9am | Haiku |
| `alert-triage` | API | on-demand | Sonnet |
| `meeting-followup` | API | on-demand | Sonnet |
| `pr-review` | GitHub PR opened | on event | Sonnet |

## CLI

```bash
sb routines templates list                     # all templates with trigger/schedule
sb routines templates list --trigger schedule  # filter by trigger type
sb routines templates show daily-ingest-sweep  # full prompt + /schedule command
sb routines templates init open-loops-review   # output prompt text to stdout
sb routines templates init pr-review -o /tmp/pr-review-prompt.txt
```

## Deploying a template

```bash
# In a Claude Code session, paste the output of:
sb routines templates show open-loops-review

# Then run the shown /schedule command, e.g.:
/schedule weekdays at 8am, scan open loops and surface highest-priority items
```

For API-triggered and GitHub-triggered routines, create via the web UI at
[claude.ai/code/routines](https://claude.ai/code/routines) — the CLI only supports scheduled triggers.

## Programmatic use

```python
from brain.routines import registry

templates = registry.all()
tpl = registry.get("alert-triage")
print(tpl.prompt)
print(tpl.trigger_type)   # TriggerType.API
print(tpl.schedule_command())
```

## Adding a template

Create a YAML file in `brain/routines/templates/`:

```yaml
name: my-routine
description: One-line description
tags: [tag1, tag2]
model: claude-haiku-4-5-20251001   # or claude-sonnet-4-6
mcp_servers: [secondbrain]

trigger:
  type: schedule              # schedule | api | github
  cron: "0 9 * * 5"          # for schedule type
  description: "every Friday at 9am"

prompt: |
  Your routine prompt here.
  Use sb CLI commands or secondbrain_* MCP tools.
```

## Smoke test

```bash
.venv/bin/python -c "
from brain.routines import registry
templates = registry.all()
print(f'{len(templates)} templates loaded')
for t in templates:
    print(f'  {t.name} [{t.trigger_type.value}]')
"
```

## Files

| File | Purpose |
|---|---|
| `__init__.py` | `registry` singleton + public exports |
| `models.py` | `RoutineTemplate`, `TriggerType`, `ScheduleConfig`, `GitHubConfig` |
| `registry.py` | `RoutineRegistry` — loads YAML files from `templates/` |
| `templates/*.yaml` | One YAML file per template |
