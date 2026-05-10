# Improvement Plan Lifecycle

Use this lifecycle for active implementation plans under `docs/plan/`.
Plans are working backlog for current component improvement work, not permanent
history.

## Status Values

| Status | Meaning | Location |
| --- | --- | --- |
| `proposed` | Scoped and reviewable, but no implementation slice has started. | `docs/plan/` |
| `active` | At least one implementation slice is underway or landed in the current branch. | `docs/plan/` |
| `implemented` | The plan's done criteria are satisfied. | move to `docs/archive/history/` or replace with active docs |
| `superseded` | A newer plan or architecture doc owns the work. | move to `docs/archive/history/` with a pointer |
| `archived` | Historical context only. | `docs/archive/` |

Only `proposed` and `active` plans should remain in `docs/plan/`.
Terminal statuses are valid lifecycle states, but they should be resolved by
moving the document out of the active plan directory.

## Required Shape

Every active plan must include:

- `Status: proposed` or `Status: active`
- `Date: YYYY-MM-DD`
- `Component scope:` with concrete source packages, directories, or commands
- a current baseline and goals
- phase sections with verification commands
- `## Non-Goals`
- `## Done Means`

Verification commands should name the narrow test loop first, then broader
checks such as `mkdocs build`, `npm run build`, or `sb dev review` when they are
relevant.

## Transition Rules

When starting work on a proposed plan, change its status to `active` in the same
diff as the first implementation slice.

When a slice lands, add a short implementation note only if it changes how the
next contributor should run or interpret the plan. Do not turn plans into
changelogs.

When the done criteria are satisfied, move durable behavior documentation into
the relevant architecture, guide, component, or reference page. Then archive or
remove the plan and regenerate `docs/INDEX.md` with:

```bash
sb codebase docs-index --write
```
