# Publishing SecondBrain Skills

Skills are procedural memory for SecondBrain. A skill is a directory with a
`SKILL.md` file that tells the runtime when to use the skill, what tools it may
need, how risky it is, and what instructions to load when selected.

The current `sb skills` surface supports three distribution paths:

- local skill folders under `./skills/`
- zip archives created with `sb skills pack`
- Python packages that expose skill roots through the `brain.skills` entry point

Use the local folder flow while developing. Use zip archives for direct sharing.
Use PyPI packaging when you want a reusable installable skill pack.

---

## Quick Start

```bash
# 1. Scaffold a new skill
sb skills create research-brief \
  --description "Use when preparing a cited research brief."

# 2. Edit the generated SKILL.md
$EDITOR skills/research-brief/SKILL.md

# 3. Validate the skill
sb skills validate --path skills --strict

# 4. Inspect how SecondBrain sees it
sb skills show research-brief --path skills --json
sb skills registry-refresh --path skills --json

# 5. Pack for local sharing
sb skills pack research-brief --path skills
```

---

## Skill Folder Layout

```text
skills/
└── research-brief/
    ├── SKILL.md
    ├── scripts/
    └── references/
```

Rules enforced by `sb skills validate`:

- The folder name must be kebab-case.
- `SKILL.md` must exist with uppercase `SKILL`.
- The frontmatter `name` must match the folder name.
- Reserved prefixes such as `claude` and `anthropic` are rejected.
- `README.md` inside a skill folder is discouraged; use `SKILL.md`.

`scripts/` and `references/` are optional but scaffolded by default because they
keep executable helpers and longer reference material out of the main prompt
until the skill actually needs them.

---

## SKILL.md Template

```markdown
---
name: research-brief
description: >-
  Use when preparing a cited research brief from local or provided sources.
version: "1.0.0"
triggers:
  - research brief
  - cited summary
negative_triggers:
  - casual summary
allowed_tools: []
required_tools: []
trust_level: local
safety_class: read_only
examples:
  - input: "Write a research brief on the Orion launch decision."
    expected: "Produces a sourced brief with local citations."
tests:
  - command: "sb skills validate --path skills --strict"
performance:
  invocations: 0
  success_rate: null
---

# Research Brief

## Instructions

1. Identify the decision, question, or topic.
2. Prefer local citations before external material.
3. Separate facts, interpretation, and open questions.
```

### Frontmatter Reference

| Field | Required | Description |
|---|---:|---|
| `name` | Yes | Skill identifier. Must be kebab-case and match the folder name. |
| `description` | Yes | Routing description. Prefer "Use when..." phrasing. |
| `version` | Strict | Semver string, for example `1.0.0`. |
| `triggers` | No | Phrases that should select the skill. |
| `negative_triggers` | No | Phrases that should suppress the skill. |
| `allowed_tools` | No | Tools the skill may use. |
| `required_tools` | Strict | Tools the skill expects to be available. |
| `trust_level` | No | One of `local`, `reviewed`, `trusted`, `experimental`, `deprecated`. |
| `safety_class` | No | One of `read_only`, `standard`, `write`, `network`, `privileged`, `destructive`. |
| `examples` | Strict | Example inputs and expected behavior. |
| `tests` | Strict | Validation commands for the skill. |
| `performance` | Strict | Optional stats such as invocations and success rate. |
| `metadata` | No | Free-form structured metadata. |

"Strict" fields are warnings in `--strict` mode today, but they are expected for
reviewed procedural memory.

---

## Local Development Commands

```bash
sb skills list --path skills
sb skills validate --path skills --strict
sb skills show research-brief --path skills --meta-only
sb skills show research-brief --path skills --full
sb skills registry-refresh --path skills --json
sb skills registry-export --json
```

`sb skills list` scans `./skills/` by default and also includes installed
`brain.skills` entry-point packages. Pass `--include-codex-home` if you also
want `$CODEX_HOME/skills`.

`sb skills registry-refresh` persists the current manifest set so the runtime
can route skills from stable metadata without loading every skill body into the
prompt.

---

## Sharing a Zip Archive

```bash
sb skills validate --path skills --strict
sb skills pack research-brief --path skills --output research-brief.zip
```

Users can import the archive into their local skill root:

```bash
sb skills add research-brief.zip --path skills
sb skills validate --path skills --strict
```

The zip must contain exactly one skill folder.

---

## Publishing a Skill Pack to PyPI

Package one or more skill folders when you want installation via:

```bash
sb skills install secondbrain-skill-research-brief
sb skills installed
sb skills list
```

### Package Layout

```text
secondbrain-skill-research-brief/
├── pyproject.toml
├── LICENSE
└── secondbrain_skill_research_brief/
    ├── __init__.py
    └── skills/
        ├── __init__.py
        └── research-brief/
            └── SKILL.md
```

### Export `SKILL_DIR`

```python
# secondbrain_skill_research_brief/skills/__init__.py
from pathlib import Path

SKILL_DIR = Path(__file__).parent
```

`SKILL_DIR` may point at a single skill folder or at a parent directory that
contains multiple skill folders.

### Declare the Entry Point

```toml
[build-system]
requires = ["setuptools>=68", "wheel"]
build-backend = "setuptools.build_meta"

[project]
name = "secondbrain-skill-research-brief"
version = "0.1.0"
description = "Research brief skill for SecondBrain"
requires-python = ">=3.12,<3.14"
dependencies = []

[project.entry-points."brain.skills"]
research-brief = "secondbrain_skill_research_brief.skills:SKILL_DIR"

[tool.setuptools.packages.find]
where = ["."]
include = ["secondbrain_skill_research_brief*"]

[tool.setuptools.package-data]
"secondbrain_skill_research_brief.skills" = ["**/*"]
```

The entry-point group must be `brain.skills`. The entry-point name should match
the skill name when the package exposes one skill.

### Build and Publish

```bash
python -m pip install build twine
python -m build
python -m twine check dist/*
python -m twine upload dist/*
```

SecondBrain's own package publish workflow uses PyPI trusted publishing for the
main `secondbrain` distribution. Third-party skill packs can use trusted
publishing or token-based `twine upload`, depending on the publisher's PyPI
setup.

---

## Naming Convention

| What | Convention | Example |
|---|---|---|
| PyPI package | `secondbrain-skill-<name>` | `secondbrain-skill-travel-planner` |
| Python package | `secondbrain_skill_<name>` | `secondbrain_skill_travel_planner` |
| Skill folder | `<name>` in kebab-case | `travel-planner` |
| Entry point group | `brain.skills` | Always this group |

---

## Release Checklist

- `sb skills validate --path skills --strict` passes.
- `sb skills show <name> --path skills --json` returns the expected metadata.
- Required tools are declared and match real runtime tool names.
- `safety_class` reflects the riskiest action the skill may perform.
- Examples and tests describe the expected behavior.
- Zip archives import cleanly with `sb skills add`.
- PyPI packages include `SKILL.md`, `scripts/`, and `references/` package data.
