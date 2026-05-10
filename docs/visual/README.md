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

- `/opt/SecondBrain/docs/visual/secondbrain-architecture.md`
  - Diagram 1 - End-to-end component topology covering CLI, serve, React UI,
    Mac shell, SDK, gateway channels, chat harness, agentic runtime, background
    sessions, daemon workers, context/memory, governance, adapters, split state,
    and quality loops
  - Diagram 2 - CLI and serve chat turn flow through `AgentHarness`, context
    assembly, policy gates, typed tool outcomes, persistence, SSE, and UI drift
    checking
  - Diagram 3 - Durable background session lifecycle for native chat, native
    agentic, and Claude/Codex bridge engines
  - Diagram 4 - Operator UI and local daemon API assembly
  - Diagram 5 - Split SQLite persistence topology, including current legacy and
    split-domain migration ranges
  - Diagram 6 - Capability and extension planes for tools, skills, MCP,
    integrations, providers, workflows, patterns, and bridges
  - Diagram 7 - Optional `sb daemon` worker loop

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
