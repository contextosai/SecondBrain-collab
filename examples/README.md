# SecondBrain Examples

Use this directory as the runnable example map for SecondBrain. The examples are
organized by the kind of value a user is trying to prove, not just by package or
API surface.

## Choose An Example

| Track | Use when you want to prove | Start here | Main surfaces |
| --- | --- | --- | --- |
| Local knowledge | Files can become grounded, citation-ready context without provider keys | `make demo-knowledge` | `sb ingest`, `sb context`, `sb ask`, `sb pack` |
| SDK snapshot | Another Python process can inspect SecondBrain state through a stable library surface | `python examples/sdk_quickstart.py` | `brain.sdk` |
| Builder patterns | Agents, retrieval, memory, streaming, and testing can be composed offline | `python examples/patterns/01_react_agent.py` | `brain.patterns` |
| Custom tool | A typed Python function can become a tool without internal imports | `python examples/custom_tool/run.py` | `@tool`, `ReActAgent`, `LocalEchoProvider` |
| Environment check-in | One RL-style workspace episode can be inspected end to end | `examples/environments/checkin/workspace-verifier-run/README.md` | `sb env`, manifests, verifiers, rollout export |
| Workforce specs | Declarative role teams can run review-first portfolio or customer-success passes | `sb workforce lint --path examples/workforce/customer_success_scouts.yaml` | `sb workforce`, background sessions, Work Graph |
| Use-case fixtures | Realistic work data can exercise ingestion, integrations, decisions, ops, support, marketing, and analytics | `scripts/sb-use-cases-setup` | CLI, chat commands, integrations, context packs |
| Travel domain | A domain-specific command group can preserve preferences and iterate on plans | `sb travel --help` | `sb travel`, travel examples |
| Antahkarana demo | Experimental cognitive-loop behavior can be inspected with a provider-backed run | `python examples/demo_antahkarana_llm.py --help` | Antahkarana, providers |

## Dimensions Covered

The examples intentionally vary along several dimensions:

| Dimension | Examples |
| --- | --- |
| Operator role | individual operator, builder, SRE, platform engineer, product lead, support lead, marketer, travel planner |
| Data shape | markdown notes, meeting transcripts, JSONL event streams, JSON MCP payloads, CSV metrics, Python scripts, notebooks |
| Runtime surface | CLI commands, chat slash commands, SDK calls, pattern APIs, integration registry, domain CLIs |
| Side effects | read-only retrieval, vault writes, index rebuilds, review-first workforce runs, integration syncs, approval-gated task execution |
| Connectivity | offline-safe first runs, optional provider-backed synthesis, optional external integrations |
| Maturity | supported core flows, builder APIs, domain surfaces, experimental cognitive demos |

## Suggested Evaluation Path

1. Run the local knowledge demo first:

   ```bash
   make quickstart
   ```

2. Inspect the builder surface:

   ```bash
   python examples/patterns/01_react_agent.py
   python examples/custom_tool/run.py
   ```

3. Seed broader work fixtures:

   ```bash
   scripts/sb-use-cases-setup
   sb ingest vault/
   sb context index
   sb ask "What release, support, and customer risks need attention?" --no-synthesize
   ```

4. Pick a focused use case from [use-cases/README.md](use-cases/README.md).

## Maintenance Rules

- Keep examples synthetic, local-first, and safe to share.
- Prefer public imports (`brain.sdk`, `brain.patterns`) over unstable internals.
- If an example needs a provider key or live integration, mark that explicitly.
- When adding a use-case fixture, update `examples/use-cases/use_case_matrix.json`,
  `examples/use-cases/README.md`, and `scripts/sb-use-cases-setup` together.
