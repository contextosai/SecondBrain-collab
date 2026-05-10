# Ops Assets

This directory contains committed operational assets for workflow execution,
context compilation, and evaluation.

## Layout

- `workflows/`: Git-versioned workflow specs (YAML/JSON)
- `workflow_templates/`: reusable workflow snippets
- `rubrics/`: evaluation rubrics and checklists
- `prompts/`: versioned prompt packs used by workflows
- `fixtures/`: sample workflow/eval inputs
- `cards/`: context annotation cards (dataset/tool/process notes)
- `knowledge/`: institutional runbooks and docs used by context indexing

## Workflow Conventions

- Keep workflow IDs stable.
- Bump `version` using semver when behavior changes.
- Do not store runtime outputs in `ops/`; outputs are written under `out/workflows/`.
