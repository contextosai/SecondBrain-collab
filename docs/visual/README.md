# Visual Docs Index

This folder contains Mermaid diagrams synced to the current runtime in
`/opt/SecondBrain`.

Last refresh: **2026-04-25**.

## Files

- `/opt/SecondBrain/media/secondbrain-infographic.png`
  - Compact repository README architecture infographic.

- `/opt/SecondBrain/media/secondbrain-infographic-detailed-v2.png`
  - Detailed market-facing infographic. Use this when explaining the public
    SecondBrain story: problem, trust loop, Memory API adoption wedge, trusted
    runtime, quality control plane, proof, and adoption path.

- `/opt/SecondBrain/docs/explanation/architecture.md`
  - Canonical architecture reference. Mental-model topology diagram +
    end-to-end chat turn and durable background session flow diagrams.

- `/opt/SecondBrain/docs/visual/example-flow.md`
  - Practical command walkthrough with current `sb chat` controls
  - Representative `/status` output and citation formats
  - `/team` behavior with/without `--subagents`
  - Event lineage record examples

## Mermaid Preview

### GitHub

Open these markdown files in GitHub. Mermaid blocks render automatically.

### Local preview

If Mermaid CLI is installed:

```bash
# Mermaid CLI renders .mmd files directly.
# Extract code blocks from markdown if you want SVG/PNG artifacts.
# mmdc -i diagram.mmd -o diagram.svg
```

No extra runtime is required for normal repository usage.
