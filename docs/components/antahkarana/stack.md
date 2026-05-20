---
title: Antahkarana Stack
status: current
last_reviewed: 2026-05-20
owner_package: brain.antahkarana
---

# Antahkarana Stack

Antahkarana is SecondBrain's cognitive layer above the execution substrate. It
does not replace the kernel, providers, tools, memory store, or local state. It
frames how a chat turn, agent run, or cognitive API call should attend, align,
judge, guard, act, learn, and reflect before or around those execution steps.

The practical runtime position is:

```text
Antahkarana -> Kernel -> Providers / Tools / Local State
```

That is the same contract implemented in `brain/antahkarana/builder.py`,
`brain/antahkarana/loop.py`, and `brain/antahkarana/stack.py`: build the
registered layers, route immutable impulses through them, persist impressions,
and return a traceable cognitive result that downstream surfaces can use.

![Antahkarana Stack hero](../../assets/antahkarana/stack-hero.png)

## Why it exists

Most agent failures are not just final-answer failures. They are failures of
attention, context selection, confidence calibration, goal alignment, policy
gating, memory promotion, and recovery under pressure. Without a cognitive
layer, those concerns tend to collapse into a single prompt and a final answer.

Antahkarana gives SecondBrain named implementation points for those concerns:

| Operator question | Implementation surface |
| --- | --- |
| What came in? | `IndriyaAdapter` normalizes source payloads. |
| What mattered? | `AttentionRouter` scores salience and assembles working memory. |
| What identity shaped the turn? | `AhamkaraLayer` enriches the payload with self-model context. |
| Which goals mattered? | `GoalRegistry` scores active-goal alignment. |
| What was decided? | `BuddhiEngine` emits strategy, plan, confidence, and next action. |
| What blocked or approved action? | `VivekaGate` and `Sabha` evaluate guardrails and consensus. |
| What happened? | `KarmaLedger` records action outcome, regret, lessons, and feedback. |
| What should become memory? | `ChittaStore` consolidates and recalls structured memories. |
| What did the system observe about itself? | `AtmanWitness` reports uncertainty, coherence, and quality. |
| Was the system under pressure? | `BhavaMonitor` emits pressure and recovery signals. |

The goal is not theatrical reasoning. The goal is a local-first agent whose
cognitive state is inspectable, testable, and auditable.

## Complete layer map

The current implementation is a twelve-layer cognitive loop with a sidecar
functional-state monitor.

![Complete Antahkarana layer map](../../assets/antahkarana/complete-layer-map.png)

The canonical flow in `CognitiveLoop.process(...)` is:

```text
Prana
  -> Indriya
  -> Dhyana
  -> Manas
  -> Ahamkara
  -> Sankalpa
  -> Karma pending-action enrichment
  -> Buddhi
  -> optional Manas/Buddhi oscillation
  -> optional Atman decision ratification
  -> Bhava Monitor
  -> Viveka
  -> Sabha
  -> Karma
  -> Chitta
  -> Atman reflection
```

That richer flow lives in `brain/antahkarana/loop.py`. The simpler
`AntahkaranaStack.pipeline(...)` helper in `brain/antahkarana/stack.py` still
keeps the older compact route:

```text
Indriya -> Manas -> Buddhi -> Viveka -> Karma -> Chitta
```

Use `CognitiveLoop` as the canonical runtime path.

## Implementation map

`brain/antahkarana/contracts.py` defines the shared contract:

- `LayerID` enumerates the twelve layers plus `bhava_monitor`.
- `Impulse` is the immutable signal sent from one layer to another.
- `Impression` is the residue a layer leaves behind: outcome, residue, and
  confidence.
- `LayerHandler` is the protocol every layer implements: `handle(...)` and
  `health()`.

`brain/antahkarana/stack.py` owns the coordination bus:

- `AntahkaranaStack.register(...)` attaches layer handlers.
- `AntahkaranaStack.send(...)` persists an impulse, invokes the target layer,
  forwards the impression to Atman when available, and persists the impression.
- `AntahkaranaStack.get_trace(...)` reconstructs the impulse/impression chain
  from SQLite.

`brain/antahkarana/builder.py` owns construction:

- `build_stack(...)` creates the stack and registers enabled layers.
- Optional dependencies such as `policy_catalog`, `decision_store`,
  `memory_store`, and `llm_provider` are attached to the stack so the loop and
  layers can close feedback paths without changing the public caller contract.
- Normal construction applies bounded tuning from
  `brain/antahkarana/tuning.yaml` unless the caller passes an explicit config.

`brain/antahkarana/loop.py` owns orchestration:

- `CognitiveLoop.process(...)` runs a single payload through the cognitive loop.
- `CognitiveResult` returns the answer, confidence, plan, karma id, block state,
  trace id, and all impressions.
- Low-confidence Buddhi decisions can oscillate back through Manas up to
  `config.max_oscillations`.
- Chitta can bridge high-importance memories into the long-term memory store
  when `chitta_memory_bridge_enabled` is active.
- Calibration, self-narrative refresh, autotune, synthesis, gap detection,
  forgetting, replay, and load-balancing helpers live on the same loop object.

Layer ownership is intentionally explicit:

| Layer | Runtime class | Primary files |
| --- | --- | --- |
| Prana | `PranaManager` | `brain/antahkarana/prana/manager.py`, `budget_bridge.py`, `energy.py` |
| Indriya | `IndriyaAdapter` | `brain/antahkarana/indriya/adapter.py`, `connectors.py`, `runtime.py` |
| Dhyana | `DhyanaLayer` | `brain/antahkarana/dhyana/session.py` |
| Manas | `AttentionRouter` | `brain/antahkarana/manas/attention.py`, `salience.py`, `working_memory.py` |
| Ahamkara | `AhamkaraLayer` | `brain/antahkarana/ahamkara/layer.py`, `model.py` |
| Sankalpa | `GoalRegistry` | `brain/antahkarana/sankalpa/registry.py`, `models.py` |
| Buddhi | `BuddhiEngine` | `brain/antahkarana/buddhi/engine.py`, `confidence.py`, `contradiction.py`, `decision_memo.py` |
| Viveka | `VivekaGate` | `brain/antahkarana/viveka/gate.py`, `checks.py`, `models.py` |
| Sabha | `Sabha` | `brain/antahkarana/sabha/consensus.py`, `agents.py`, `debate.py` |
| Karma | `KarmaLedger` | `brain/antahkarana/karma/ledger.py`, `models.py`, `replay.py` |
| Chitta | `ChittaStore` | `brain/antahkarana/chitta/store.py`, `consolidation_pipeline.py`, `synthesis.py`, `temporal.py` |
| Atman | `AtmanWitness` | `brain/antahkarana/atman/witness.py`, `narrative.py` |
| Bhava Monitor | `BhavaMonitor` | `brain/antahkarana/functional_state/monitor.py`, `policy.py`, `recovery.py`, `schema.py` |

## Request to reliable action

The user-facing story is a reliability pipeline: sense, attend, align, decide,
guard, learn, and reflect.

![Antahkarana request to reliable action](../../assets/antahkarana/request-to-reliable-action.png)

In code, those stages map to concrete calls inside `CognitiveLoop.process(...)`:

1. **Sense:** Indriya receives a `percept` impulse and normalizes the payload.
2. **Attend:** Manas receives an `attended` impulse, computes salience, and
   builds working memory.
3. **Align:** Ahamkara enriches identity context and Sankalpa adds goal
   alignment.
4. **Decide:** Buddhi receives a `reason` impulse and emits strategy,
   confidence, plan, answer, and best next action.
5. **Guard:** Bhava Monitor can hard-gate degraded functional states; Viveka
   can reject action proposals; Sabha can reject weak proposals by consensus.
6. **Learn:** Karma records the action/outcome ledger and Chitta consolidates
   memory from the residue.
7. **Reflect:** Atman receives a `reflect` impulse and reports uncertainty,
   coherence, and quality.

The important part is the artifact chain. Every layer returns an `Impression`.
Every impression is associated with a `trace_id`. The stack persists those
records in the Antahkarana SQLite schema so operators can inspect what happened
after the run.

## Runtime surfaces

### Chat

`sb chat` uses Antahkarana by default. The integration lives in
`brain/chat/antahkarana.py`:

- `infer_antahkarana_priority(...)` maps user text to a priority value.
- `build_chat_antahkarana_context(...)` builds the stack, runs
  `CognitiveLoop.process(...)`, summarizes the result, and renders a compact
  `[Antahkarana]` context block for the chat provider.
- `summarize_antahkarana_result(...)` extracts the operator-facing summary:
  focus, salience, plan, decision, identity context, guardrail state, memory
  effects, next actions, and uncertainty.
- `AntahkaranaDecisionBridge` can emit cognitive outcomes into the runtime
  decision store when one is available.

Operator commands:

```bash
sb chat
sb chat --no-antahkarana
```

Use `--no-antahkarana` when you need a plainer debugging surface or direct
comparison against a non-cognitive chat turn.

### CLI

The CLI bridge lives in `brain/cli/antahkarana_cmd.py`.

Useful commands:

```bash
sb antahkarana status
sb antahkarana process "What should I focus on today?"
sb antahkarana focus
sb antahkarana salience "urgent production issue"
sb antahkarana chitta
sb antahkarana goals
sb antahkarana karma
sb antahkarana self
sb antahkarana dhyana
sb antahkarana trace <trace_id>
```

The CLI path uses the same `build_stack(...)` and `CognitiveLoop(...)`
implementation, so status, trace, focus, memory, goals, and process output are
not separate mock surfaces.

### SDK and serve API

Builder integrations should prefer `brain.sdk` instead of importing runtime
internals directly. The SDK surface is documented in
[api.md](api.md).

Key calls:

```python
from brain.sdk import SecondBrain

sb = SecondBrain.local()
result = sb.process_cognitive("What should I focus on today?")
layers = sb.cognitive_layers()
manas = sb.cognitive_layer_state("manas")
stack = sb.cognitive_stack_state(limit=10)
```

`sb serve` exposes the same read-only cognitive inspection and bounded process
surface over HTTP:

```text
GET  /sdk/cognitive/health
GET  /sdk/cognitive/snapshot
GET  /sdk/cognitive/layers
GET  /sdk/cognitive/layers/{layer_id}
GET  /sdk/cognitive/state
GET  /sdk/cognitive/goals
GET  /sdk/cognitive/karma
GET  /sdk/cognitive/chitta
GET  /sdk/cognitive/identity
GET  /sdk/cognitive/functional-state
POST /sdk/cognitive/process
GET  /sdk/cognitive/traces/{trace_id}
```

## Deterministic core, optional LLM enrichment

Antahkarana is designed to keep a deterministic path working without an LLM
provider. LLM-backed prompts can enrich selected layers, but they should refine
bounded local behavior rather than replace it.

Examples:

- Manas can use `antahkarana.manas.attention` to nudge a deterministic salience
  score within a bounded range.
- Buddhi can use `antahkarana.buddhi.reasoning` and
  `antahkarana.buddhi.decision_memo` to refine strategy and memo text.
- Viveka can use prompt-backed consequence, precedent, or yama/niyama checks
  on top of deterministic policy checks.
- Chitta can use consolidation and svadhyaya prompts to extract memories and
  synthesize higher-order value memories.
- Atman can use reflection prompts while still computing local uncertainty,
  coherence, and quality.

Prompt specs are discoverable through:

```bash
sb prompts list --tag antahkarana
```

## Persistence and audit

The stack persists every impulse and impression through
`brain/antahkarana/db.py`:

- `antahkarana_impulses` records source, target, kind, payload, trace id,
  priority, and TTL.
- `antahkarana_impressions` records layer, outcome, residue, confidence, and
  creation time.

Layer-specific stores extend that audit trail:

- `manas_salience_log` and `manas_focus_history`
- `ahamkara_profile` and `ahamkara_social_graph`
- `sankalpa_goals`
- `karma_ledger`
- `chitta_memories` and `chitta_tensions`
- `sabha_deliberations`
- functional-state telemetry from Bhava Monitor

This is what makes Antahkarana useful for explainability. It does not ask the
model to justify itself after the fact; it records cognitive residues as the
runtime moves through the loop.

## Testing and validation

Focused tests live near each integration surface:

- `tests/chat/test_chat_antahkarana.py`
- `tests/chat/test_chat_runtime.py`
- `tests/kernel/test_kernel_antahkarana_bridge.py`
- `tests/kernel/test_kernel_bootstrap.py`
- `tests/codebase/test_chitta_code_store.py`
- `tests/autotune/test_chitta_evals.py`
- `tests/work_graph/test_service.py`

Useful validation commands:

```bash
.venv/bin/python -m pytest tests/chat/test_chat_antahkarana.py -q
.venv/bin/python -m pytest tests/kernel/test_kernel_antahkarana_bridge.py -q
mkdocs build
```

For broad project validation, use:

```bash
sb dev review
```

## Design constraints

Keep these constraints intact when changing the stack:

- Deterministic policy stays in code, not model judgment.
- Optional LLM calls refine bounded behavior; they do not become mandatory for
  the cognitive loop to work.
- Layer outputs should remain inspectable through `Impression.residue`,
  `confidence`, and persisted trace state.
- The SDK should stay read-only for inspection surfaces unless a mutation is
  explicitly designed and governed.
- Chat, CLI, SDK, and serve routes should stay aligned on the same core builder
  and loop implementation.

## Related docs

- [overview.md](overview.md)
- [api.md](api.md)
- [../../how-to/chat.md](../../how-to/chat.md)
- [../../reference/builder-apis.md](../../reference/builder-apis.md)
- [../../reference/memory-api.md](../../reference/memory-api.md)
