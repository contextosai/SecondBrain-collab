---
title: SecondBrain
status: current
last_reviewed: 2026-05-10
owner_package: brain
---

# SecondBrain

A local-first runtime for grounded retrieval, durable memory, governed tool
execution, and agent workflows. Everything runs on your machine: your vault,
your indexes, your decisions, your traces.

## Pick a path

| Goal | Start here |
| --- | --- |
| **Try it** in 5 minutes, no provider keys | [Tutorials → Quickstart](tutorials/quickstart.md) |
| **Use it** with your own vault | [How-to → Ingest and index](how-to/ingest-and-index.md) → [Chat](how-to/chat.md) |
| **Compile company know-how** into agent skills | [How-to → Company Brain](how-to/company-brain.md) |
| **Audit Company Brain readiness** | [Reference → Company Brain Readiness Checklist](company-brain-readiness-checklist.md) |
| **Build with it** — extend the runtime | [Reference → Builder APIs](reference/builder-apis.md) · [Patterns](reference/patterns/index.md) · [Builders → Add a tool](builders/add-a-tool.md) · [Agent runtime toolsets](harness/toolsets.md) |
| **Operate local agents** — model fit and isolation | [Reference → Local Agent Stack](reference/local-agent-stack.md) |
| **Improve it** with replayable evidence | [User Guides → Improvement Loop](user-guides/improvement-loop/overview.md) |
| **Understand it** — design rationale | [Explanation → Architecture](explanation/architecture.md) |
| **Recover from bad actions** — reversibility, compensation, autonomy, audit | [Explanation → Survival Layer](explanation/survival-layer.md) |
| **Contribute** to the repo | [Contributor → Quickstart](contributor/quickstart.md) |

## Layout

These docs follow [Diátaxis](https://diataxis.fr/):

- **[Tutorials](tutorials/quickstart.md)** — learning-oriented, complete in 5–15 minutes.
- **[How-to](how-to/ingest-and-index.md)** — task-oriented recipes for specific jobs.
- **[Reference](reference/cli.md)** — information-oriented, exhaustive. Auto-generated from code.
- **[Explanation](explanation/architecture.md)** — understanding-oriented design rationale.

Plus deep dives in **[Components](components/kernel/overview.md)**,
**[Environments](components/environments/overview.md)**, **[Harness
internals](harness/index.md)**, and **[Contributor docs](contributor/quickstart.md)**.

A flat alphabetical index of every page lives at [`pages-index.md`](pages-index.md) (auto-generated).

## When docs and code disagree

Trust, in order:

1. `sb --help` and subcommand help.
2. Current code under `brain/`.
3. Current tests under `tests/`.
4. The active docs linked here.

Reference pages under `docs/reference/` are **regenerated from the live
registries** — `sb docs check` (run by CI on every PR) fails the build if
they drift. The CLI reference, providers table, and decision-namespace catalog
are always current with the code on `main`.
