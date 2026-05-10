# SecondBrain

A local-first runtime for grounded retrieval, durable memory, governed tool
execution, and agent workflows. Everything runs on your machine: your vault,
your indexes, your decisions, your traces.

## Pick a path

| Goal | Start here |
| --- | --- |
| **Try it** in 5 minutes, no provider keys | [Tutorials → Quickstart](tutorials/quickstart.md) |
| **Use it** with your own vault | [How-to → Ingest and index](how-to/ingest-and-index.md) → [Chat](how-to/chat.md) |
| **Build with it** — extend the runtime | [Reference → Builder APIs](reference/builder-apis.md) · [Patterns](reference/patterns/index.md) · [Builders → Add a tool](builders/add-a-tool.md) |
| **Understand it** — design rationale | [Explanation → Architecture](explanation/architecture.md) |
| **Contribute** to the repo | [Contributor → Quickstart](contributor/quickstart.md) |

## Layout

These docs follow [Diátaxis](https://diataxis.fr/):

- **[Tutorials](tutorials/quickstart.md)** — learning-oriented, complete in 5–15 minutes.
- **[How-to](how-to/ingest-and-index.md)** — task-oriented recipes for specific jobs.
- **[Reference](reference/cli.md)** — information-oriented, exhaustive. Mostly auto-generated from code.
- **[Explanation](explanation/architecture.md)** — understanding-oriented, design rationale.

Plus deep-dives in **[Components](components/kernel/overview.md)**, **[Harness internals](harness/index.md)**, and **[Contributor docs](contributor/quickstart.md)**.

A flat alphabetical index of every page lives at [`pages-index.md`](pages-index.md) (auto-generated).

## When docs and code disagree

Trust, in order:

1. `sb --help` and subcommand help.
2. Current code under `brain/`.
3. Current tests under `tests/`.
4. The active docs linked here.

Docs that drift are bugs. The reference pages under `docs/reference/` will be
auto-generated from the live CLI schema and registries (PR4) — `make
docs-check` will fail CI on drift.
