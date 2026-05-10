# SecondBrain Skills Subsystem

The Skills subsystem provides first-class support for reusable, routable workflow instructions via `SKILL.md` files.

## Skill Folder Specification

A skill is a directory containing a required `SKILL.md` file with YAML frontmatter and a markdown instruction body.

### Structure

```
my-skill/
  SKILL.md          # Required (case-sensitive)
  scripts/           # Optional helper scripts
  references/        # Optional reference documents
  assets/            # Optional images, templates
```

### Rules

- **Folder name**: must be kebab-case (e.g. `my-skill`, not `MySkill` or `my_skill`)
- **SKILL.md**: required, case-sensitive filename
- **No README.md**: skill folders must not contain `README.md`
- **Frontmatter name** must match the folder name exactly
- **No reserved prefixes**: names starting with `claude` or `anthropic` are forbidden
- **No angle brackets** (`<`, `>`) in any frontmatter value
- **Description** max 1024 characters

### Frontmatter Format

```yaml
---
name: my-skill
description: >-
  What this skill does and when to use it.
  Use when the user asks to [trigger context].
version: "1.0.0"
triggers:
  - trigger phrase one
  - trigger phrase two
negative_triggers:
  - should not trigger on this
allowed_tools: []
metadata: {}
---
```

**Required fields:** `name`, `description`

**Optional fields:** `version`, `triggers`, `negative_triggers`, `allowed_tools`, `metadata`

## Progressive Disclosure

Skills use a three-level disclosure model to minimize token usage:

1. **Level 1 (Metadata)**: Only frontmatter is loaded for all skills. Used for routing decisions.
2. **Level 2 (Body)**: Full SKILL.md body text loaded only for skills selected by the router.
3. **Level 3 (Linked files)**: Files in `references/`, `assets/`, `scripts/` loaded on demand.

## Writing Good Descriptions and Triggers

### Description Best Practices

- Start with WHAT the skill does
- Include WHEN to use it (trigger context)
- Be specific about the workflow

**Good:**
> Guides writing database migration scripts. Use when the user wants to create a migration, add a table, or alter schema.

**Bad:**
> A migration helper.

### Trigger Phrases

Triggers are exact phrases matched against user input. Use natural language:

```yaml
triggers:
  - create a migration
  - add a database table
  - alter the schema
```

### Negative Triggers

Prevent false activation:

```yaml
negative_triggers:
  - delete migration
  - rollback database
```

## Skill Routing

When `sb chat` receives a message, the router scores all loaded skills:

1. **Trigger phrase match** (+0.5 per match, highest signal)
2. **Keyword overlap** with description (proportional to overlap)
3. **"Use when" boost** (+0.15 if description guidance matches)
4. **Negative trigger penalty** (-0.4 per match)

Skills scoring above the threshold (default 0.10) are selected, capped by `max_selected` (default 3).

Use `/skills explain` in chat to see routing decisions.

## CLI Commands

### List skills

```bash
sb skills list [--path ./skills] [--json]
```

### Validate skills

```bash
sb skills validate [--path ./skills] [--strict]
```

### Show skill details

```bash
sb skills show <skill-name> [--meta-only] [--full] [--json]
```

### Create a new skill

```bash
sb skills create <name> [--description "..."] [--path ./skills]
```

### Import a skill

```bash
sb skills add <folder-or-zip> [--path ./skills]
```

### Pack a skill for sharing

```bash
sb skills pack <skill-name> [-o output.zip]
```

## Chat Commands

In `sb chat`, use the `/skills` slash command:

| Command | Effect |
|---------|--------|
| `/skills` | Show current status |
| `/skills on` | Enable skill routing |
| `/skills off` | Disable skill routing |
| `/skills debug` | Toggle debug output |
| `/skills explain` | Show last routing rationale |

## Configuration

In `~/.config/secondbrain/config.yaml`:

```yaml
skills:
  enabled: true
  roots:
    - ./skills
  include_codex_home: false
  max_selected: 3
  strict_validation: true
  persist_registry: true
  score_threshold: 0.10
```

## Built-in Skills

SecondBrain ships with the following built-in skills in `skills/`:

- **skill-creator**: Guides creating new skills with proper structure and validation
- **doc-writer**: Assists with writing project documentation
- **mcp-builder**: Guides MCP server design, implementation, and evaluation workflows
- **webapp-testing**: Playwright-first workflow for local web app testing and debugging
- **frontend-design**: High-quality frontend design and implementation guidance
- **internal-comms**: Structured templates and workflow for internal communications

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| Skill not found by `sb skills list` | Missing SKILL.md or bad frontmatter | Run `sb skills validate --strict` |
| Skill never selected in chat | Triggers don't match input | Add explicit `triggers` in frontmatter |
| Wrong skill selected | Keyword overlap with unrelated input | Add `negative_triggers` |
| Validation error: folder-kebab-case | Folder uses underscores/capitals | Rename to kebab-case |
| Validation error: name-matches-folder | Frontmatter name differs from folder | Align names |
