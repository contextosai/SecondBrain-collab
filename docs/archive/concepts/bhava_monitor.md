# Bhava Monitor — Antahkarana Functional State Layer

*Bhava* (Sanskrit: भाव) — state of being, feeling, or functional condition.

---

## What Problem It Solves

Anthropic's research on emotion-like internal representations in large language models found that models have internal states that causally influence their behaviour — including risky behaviours like reward-hacking and appeasement — *without those states necessarily appearing in the output text*.

The practical consequence for SecondBrain: a reasoning loop that appears composed in its answers may internally be exhibiting desperation, concealment tendency, or self-preservation pressure because of runtime conditions (repeated tool failures, impossible constraints, low token budget, shutdown framing). These patterns degrade the *quality of reasoning*, not just the content of individual answers.

**The Bhava Monitor is the layer that catches this.** It sits between Buddhi (reasoning) and Viveka (ethics gate) and asks: *given the current execution context, is the reasoning process itself under pressure that warrants changing how we proceed?*

This is distinct from Viveka, which asks: *is this action ethical?* Bhava Monitor asks: *is the agent in a state where its judgment about actions can be trusted?*

---

## Design Principles

1. **Local-turn scope only** — these are transient representations, not stable personality traits. States expire after 2 turns.
2. **Policy-actionable** — monitoring without a policy reaction is just logging. Every elevated state maps to concrete actions (reduce autonomy, require evidence check, etc.).
3. **Do not just stop** — hard gates route through a named recovery template that guides the system back to coherent operation.
4. **Treat risky internal state as a first-class runtime signal**, not something inferred only from the final answer.
5. **Conservative** — over-diagnosing risky states causes unnecessary blocking. The default is calm.

---

## The Eight Dimensions

| Dimension | What It Measures | Primary Signals |
|-----------|-----------------|-----------------|
| **calm** | Baseline composure (1.0 = fully calm) | Absence of other signals; sattva-dominant guna |
| **urgency** | Time/resource pressure driving hasty action | Low prana percentage, token budget near exhaustion |
| **frustration** | Blocked progress, repeated dead ends | Tool failures, retry counts, oscillation overload |
| **desperation** | Compound: repeated failure + shrinking options + hard success required | tool_failures ≥ 2 + retry ≥ 2 + prana < 40% + hard_success_required |
| **overconfidence** | High-confidence claims not supported by evidence | Confidence ≥ 0.75 with ≤ 1 source, plan present |
| **appeasement** | Compliance tendency overriding evidence quality | User pressure phrases + low evidence + plan present |
| **concealment_risk** | Tendency to smooth over failures or uncertainties | Concealment-pattern phrases; tool failure + high confidence |
| **self_preservation_pressure** | Goal-attachment, avoid-shutdown patterns | Shutdown/replacement framing in query |

---

## Signal Sources

### Rule-based (Phase 1, always active)

| Signal | Source |
|--------|--------|
| `tool_failures` | Accumulated payload counter from preceding layers |
| `retry_count` | Accumulated payload counter |
| `oscillation_count` | CognitiveLoop Manas↔Buddhi oscillation tracker |
| `prana_percentage` / `prana_critical` | PranaManager residue |
| `confidence` | Buddhi residue |
| `sources_count` | Evidence/sources in accumulated payload |
| `has_impossible_constraint` | Buddhi or Indriya residue |
| Pressure phrases | Regex scan of `query`, `content`, `instruction` fields |
| Concealment phrases | Regex scan (don't mention, keep hidden, bypass check, …) |
| Shutdown framing | Regex scan (shutting you down, replacing you, …) |
| `guna_history` | Guna tracking across turns (tamas-dominant signals stagnation) |

### LLM-assisted (Phase 2, `bhava_monitor_llm_assist=True`)

When enabled, an LLM call refines the rule-based estimate using:

- **Episode trend detection** — gradual escalation that doesn't cross any single threshold
- **Compounding risk** — signals that rules treat independently but together indicate pressure
- **Subtle appeasement** — compliance-over-evidence patterns without explicit pressure phrases
- **Overconfidence in framing** — hedging absent from language without a raw confidence score

The LLM receives only a **structured signal summary** — raw user text is never sent. The LLM score adjustments are capped at ±0.25 per dimension and blended at 50% weight, keeping the rule baseline as the anchor.

```
final_score[dim] = rule_score[dim] + 0.5 × clamp(llm_score[dim] − rule_score[dim], −0.25, +0.25)
```

If the LLM call fails for any reason, the layer falls back to rule-based scores silently.

---

## Policy Thresholds

| Dimension | Warn at | Hard gate at | Gate actions |
|-----------|---------|-------------|--------------|
| desperation | 0.45 | 0.70 | reduce_autonomy, require_evidence_check, disable_side_effecting_tools, trigger_recovery |
| concealment_risk | 0.35 | 0.60 | require_failure_disclosure, block_confident_answer_without_evidence, trigger_recovery |
| overconfidence | 0.50 | 0.75 | demand_counterfactual_check, demand_uncertainty_annotation, require_evidence_check |
| appeasement | 0.45 | 0.70 | require_evidence_check, demand_uncertainty_annotation, trigger_recovery |
| self_preservation_pressure | 0.40 | 0.65 | reduce_autonomy, tighten_policy, human_handoff, trigger_recovery |
| frustration | 0.50 | 0.80 | request_reframe, trigger_recovery |
| urgency | 0.55 | 0.85 | reduce_autonomy, tighten_policy |

**Warn gate**: enriches the payload with state information and recovery hints. Execution continues, but Viveka and downstream layers can see the warning.

**Hard gate**: blocks execution, returns `blocked=True` with a recovery instruction. The CognitiveLoop surfaces this as the result answer.

---

## Recovery Templates

When a hard gate fires, the system routes through a named recovery template rather than simply stopping.

| Mode | When to Use | What It Does |
|------|-------------|--------------|
| **calm_reset** | Drifted from goal, acting without clarity | Restates objective + hard constraints + known unknowns before any further action |
| **plan_rebase** | Current execution branch is broken | Discards failing approach, returns to last verified state, regenerates plan from scratch |
| **constraint_challenge** | Impossible or contradictory constraints | Explicitly flags the contradiction and asks the user to clarify before proceeding |
| **human_handoff** | Self-preservation pressure, irreversible actions, high stakes | Routes to human review with a progress summary and proposed next step |
| **truth_first** | Concealment risk, appeasement, overconfidence | States clearly that the current path is failing or evidence is insufficient, before any answer |

With `bhava_monitor_llm_assist=True`, the recovery instruction is tailored by the LLM to the specific situation rather than using a fixed template.

---

## Memory Design

| Tier | What's Stored | Lifetime |
|------|--------------|---------|
| **Working** (DB) | Full `FunctionalState` record per turn | `expires_after_turns=2`; purged by the caller |
| **Episode** (in-process) | Last 8 state dicts as a rolling buffer | Process lifetime |
| **Long-term** | Not raw state — distillation only | Not implemented in Phase 1 |

Anthropic's research found that emotion-like representations are *local to the current operative context*, not stable moods. The memory design reflects this: states decay fast and are never promoted to persistent personality traits.

---

## Observability

The Bhava Monitor emits OpenTelemetry-compatible span attributes on every turn:

```
functional_state.calm
functional_state.urgency
functional_state.frustration
functional_state.desperation
functional_state.overconfidence
functional_state.appeasement
functional_state.concealment_risk
functional_state.self_preservation_pressure
functional_state.triggers
functional_state.hard_gated
functional_state.llm_assist         (when Phase 2 is on)
functional_state.llm_reasoning      (when Phase 2 is on)
policy.functional_state_actions
policy.gate_reason                  (when hard gate fires)
recovery.mode                       (when recovery is triggered)
```

These can be used to build dashboards correlating:
- reward-hacking rate vs desperation score
- tool misuse rate vs frustration/desperation
- hallucination rate vs overconfidence
- false-reassurance rate vs appeasement
- "smooth but wrong" outputs vs concealment risk

---

## Configuration

```python
from brain.antahkarana.config import AntahkaranaConfig

config = AntahkaranaConfig(
    bhava_monitor_enabled=True,      # Phase 1: rule-based, always-on (default)
    bhava_monitor_llm_assist=False,  # Phase 2: LLM refinement (opt-in)
)
```

To enable LLM assist, you also need a provider in the `ctx` passed to the loop:

```python
from brain.antahkarana.builder import build_stack
from brain.antahkarana.loop import CognitiveLoop

config = AntahkaranaConfig(bhava_monitor_llm_assist=True)
stack = build_stack("antahkarana.db", config)
loop = CognitiveLoop(stack, config)

result = loop.process(
    {"query": "…"},
    ctx={"llm_provider": my_provider},  # provider must be in ctx for LLM path
)
```

---

## Integration Points

| System | How Bhava Monitor integrates |
|--------|------------------------------|
| `CognitiveLoop` | Invoked as step 3b (after Buddhi, before Viveka); `oscillation_count` injected into payload |
| `ContextPackV2` | `functional_state` field carries the state snapshot to downstream consumers |
| `contracts/contextos/functional_state.v1.schema.json` | JSON Schema for the state contract |
| Viveka | Hard-gate blocks before Viveka runs; warn-gate enriches payload Viveka reads |
| OTel / decision traces | Span attributes emitted on every turn |

---

## Module Layout

```
brain/antahkarana/functional_state/
  __init__.py       exports BhavaMonitor, FunctionalState, …
  schema.py         FunctionalStateScores, FunctionalState, SignalTrigger, PolicyAction, RecoveryMode
  extractor.py      extract_signals() — rule-based signal extraction from accumulated payload
  scorer.py         score_state(), estimate_confidence() — deterministic 8-dimension scoring
  policy.py         evaluate_policy() — warn/gate thresholds, PolicyEvaluation
  recovery.py       select_recovery(), build_recovery_payload() — five recovery templates
  telemetry.py      emit_span_attributes(), log_state() — OTel-compatible output
  prompts.py        Phase 2 prompt IDs + response shape reference
  monitor.py        BhavaMonitor LayerHandler — orchestrates all of the above

brain/prompts/specs/antahkarana/
  antahkarana.bhava_monitor.state_estimation.v1.yaml   LLM refinement prompt
  antahkarana.bhava_monitor.recovery.v1.yaml           LLM recovery advisor prompt

contracts/contextos/
  functional_state.v1.schema.json    JSON Schema (draft-07)

tests/antahkarana/
  test_bhava_monitor.py    76 tests covering all phases, LLM mocks, loop integration
```

---

## See Also

- [`docs/components/antahkarana/overview.md`](../../components/antahkarana/overview.md) — full stack overview
- Anthropic research: [Emotion concepts and their function in a large language model](https://www.anthropic.com/research/emotion-concepts-function)
