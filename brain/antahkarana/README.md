# Antahkarana Stack

Vedic-inspired engineering model for SecondBrain. Transforms the system from a
tool collection into an inspectable runtime loop of attention, judgment,
identity, memory, guardrails, witness-style audit, and pressure monitoring.

Boundary note: the implementation keeps historical names such as `AtmanWitness`
and `DhyanaLayer` for compatibility. Operator-facing surfaces should use the
blog-aligned framing in `docs/components/antahkarana/stack.md`: Manas, Buddhi,
Chitta, and Ahamkara are the traditional inner-faculty anchor; the wider stack
is a modern runtime responsibility map. The machine is not described as having
Atma.

**PRD:** [docs/vedic-architecture-prd.md](../../docs/archive/concepts/vedic-architecture-prd.md)
**Implementation plan:** [docs/vedic-architecture-implementation-plan.md](../../docs/archive/concepts/vedic-architecture-implementation-plan.md)

---

## Start Here

This README is the long-form architecture reference. For day-to-day operation,
tuning, trace debugging, and autotune workflow, start with
[`OPERATING.md`](OPERATING.md).

Use the package docs this way:

- [`OPERATING.md`](OPERATING.md) - run, tune, debug, and validate the stack
- this README - understand the full layer model and public API
- each layer README - inspect one layer's local responsibilities
- `tuning.yaml` - stable numeric calibration surface used by the
  `antahkarana_loop` autotune lane
- `contracts.py` and `stack.py` - impulse/impression contracts and routing

If you are changing behavior, keep the deterministic path working without an LLM
provider. Prompt-backed enrichment should refine local behavior, not replace it.

---

## Table of Contents

1. [Start Here](#start-here)
2. [Architecture Overview](#architecture-overview)
3. [Quick Start](#quick-start)
4. [Core Concepts](#core-concepts)
5. [The Twelve Layers](#the-twelve-layers)
6. [The Cognitive Loop](#the-cognitive-loop)
7. [CLI Reference](#cli-reference)
8. [Configuration](#configuration)
9. [Database Schema](#database-schema)
10. [Python API](#python-api)
11. [Testing](#testing)
12. [Design Principles](#design-principles)
13. [Vedic Mapping](#vedic-mapping)
14. [Implementation Coverage](#implementation-coverage)

---

## Architecture Overview

```
┌─────────────────────────────────────────────────────────────┐
│                    ATMAN (Witness/Meta)                      │
│          reflection · uncertainty · self-monitoring          │
├─────────────────────────────────────────────────────────────┤
│                                                             │
│  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌───────────┐  │
│  │ INDRIYA  │→ │  MANAS   │→ │  BUDDHI  │→ │  KARMA    │  │
│  │ perceive │  │ attend   │  │ decide   │  │ act+learn │  │
│  └──────────┘  └──────────┘  └──────────┘  └───────────┘  │
│       ↑              ↕              ↕              │        │
│       │         ┌──────────┐  ┌──────────┐        │        │
│       │         │  CHITTA  │  │ AHAMKARA │        │        │
│       │         │ remember │  │ "I am"   │        │        │
│       │         └──────────┘  └──────────┘        │        │
│       │                                           ↓        │
│  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌───────────┐  │
│  │ SANKALPA │  │  VIVEKA  │  │  DHYANA  │  │   SABHA   │  │
│  │ intend   │  │ guard    │  │ focus    │  │ consensus │  │
│  └──────────┘  └──────────┘  └──────────┘  └───────────┘  │
│                                                             │
│                    PRANA (Runtime Energy)                    │
│       scheduling · budgets · heartbeat · wake/sleep         │
└─────────────────────────────────────────────────────────────┘
```

**Canonical runtime flow:**
Prana -> Indriya -> Dharana/Dhyana -> Manas -> Ahamkara/Sankalpa -> Buddhi
-> Viveka -> Karma -> Chitta -> Witness/Sakshi

**Identity enrichment:** Ahamkara colors every Buddhi decision.
**Ethics gate:** Viveka blocks every Karma action that fails checks.
**Wisdom loop:** Shravana (capture) → Manana (reflect) → Nididhyasana (consolidate).

**Implemented now:** the loop is wired end-to-end, `manas` assembles working context from focus + memory + identity + goals, `karma` leaves structured effects, and `chitta` consolidates those effects as trace-linked impressions. When an LLM provider is available, the loop can also enrich selected layers with bundled Antahkarana prompts while preserving deterministic fallback behavior.

**Tunable now:** normal stack construction applies the bounded overlay in
`tuning.yaml` unless the caller passes an explicit config. That overlay is the
only file mutated by the `antahkarana_loop` autotune lane; implementation code,
fixtures, tests, and evaluator code remain frozen during lane runs.

---

## Quick Start

### From the CLI

```bash
# Check that all layers are healthy
sb antahkarana status

# Run a question through the full cognitive loop
sb antahkarana process "What should I focus on today?"

# Set up your identity (Ahamkara self-model)
sb antahkarana self --set-role "founder"
sb antahkarana self --set-theme "scaling the product"
sb antahkarana self --set-value "transparency"
sb antahkarana self   # view the model

# Register goals (Sankalpa)
sb antahkarana goals --add "Ship runtime responsibility map v1" --priority 0.9
sb antahkarana goals  # list active goals

# Inspect memory (Chitta)
sb antahkarana chitta                  # stats
sb antahkarana chitta "architecture"   # search

# Review action history (Karma)
sb antahkarana karma             # recent actions
sb antahkarana karma --lessons   # extracted lessons
sb antahkarana karma --regrets   # things to not repeat

# Enter focus-control mode (Dharana/Dhyana)
sb antahkarana dhyana --start "deep architecture work" --duration 60
sb antahkarana dhyana            # check session status
sb antahkarana dhyana --end      # exit, release buffered interrupts

# Debug attention scoring (Manas)
sb antahkarana salience "urgent: production is down"
sb antahkarana focus   # what the system is currently attending to

# Trace a previous run
sb antahkarana trace <trace_id>

# Inspect the bundled LLM prompt set
sb prompts list --tag antahkarana
```

### From Python

```python
from brain.antahkarana.builder import build_stack
from brain.antahkarana.loop import CognitiveLoop

# Build the full stack (all enabled layers)
stack = build_stack("/path/to/antahkarana.db")

# Run the Shravana-Manana-Nididhyasana loop
loop = CognitiveLoop(stack)
result = loop.process({
    "query": "What should I focus on today?",
    "content": "What should I focus on today?",
})

print(f"Confidence: {result.confidence:.2f}")
print(f"Blocked: {result.blocked}")
print(f"Trace: {result.trace_id}")
print(f"Steps: {len(result.impressions)}")
```

---

## Core Concepts

### Deterministic Core, Optional LLM Enrichment

Every Antahkarana layer still has a deterministic implementation. If a live
provider is present in the runtime context, selected layers also render
versioned prompts from `brain/prompts/specs/antahkarana/` and use the returned
JSON as bounded enrichment rather than as a hard dependency.

Prompt-backed layers currently include:
- `manas` attention assessment
- `buddhi` reasoning and decision memo generation
- `chitta` consolidation
- `ahamkara` identity enrichment
- `karma` reflection
- `viveka` consequence checks
- `sabha` deliberation
- `atman` reflection

Prompt specs are discoverable from the CLI with `sb prompts list --tag antahkarana`.

### Impulse (Vedic: vritti)

A signal flowing between layers. Impulses are classified by one of the five Patanjali Vrittis (Pramana, Viparyaya, Vikalpa, Nidra, Smriti). They are **frozen** (immutable) and carry a payload from one layer to another.

```python
Impulse(
    source=LayerID.INDRIYA,     # where it came from
    target=LayerID.MANAS,       # where it's going
    kind="percept",             # what type of signal
    payload={"content": "..."},  # the data
    trace_id="abc123",          # links all steps in one run
    priority=0.5,               # 0=background, 1=urgent
    ttl_ms=30_000,              # time-to-live
    vritti=Vritti.PRAMANA,      # type of mental modification
)
```

### Impression (Vedic: samskara)

A residue left by processing an impulse. Impressions carry the outcome and
any data to pass forward.

```python
Impression(
    impulse_id="...",           # which impulse produced this
    layer=LayerID.MANAS,        # which layer processed it
    outcome="accepted",         # "accepted", "rejected", "deferred", "transformed"
    residue={"score": 0.8},    # data for downstream layers
    confidence=0.8,            # how confident is this layer
)
```

### LayerHandler Protocol

Every layer implements this protocol:

```python
class LayerHandler(Protocol):
    layer_id: LayerID

    def handle(self, impulse: Impulse, ctx: Any) -> Impression: ...
    def health(self) -> dict[str, Any]: ...
```

### AntahkaranaStack

The central coordination bus. Layers register handlers; impulses route between
them. Every impulse and impression is persisted to SQLite for auditability.

```python
stack = AntahkaranaStack(db_path="antahkarana.db")
stack.register(some_layer)
impression = stack.send(impulse)
```

---

## The Twelve Layers

### 1. Indriya — Perception

**Package:** `brain/antahkarana/indriya/`
**Class:** `IndriyaAdapter`

The sensory gateway. Normalizes raw input into a standard format before
forwarding to Manas.

**What it does:**
- Copies `raw_text` → `content` if content is missing
- Adds `source_type` (defaults to "unknown")
- Adds `timestamp`
- Returns `outcome="accepted"` with normalized payload

**Supported source types:** cli, api, webhook, file, email, calendar, message, sensor, vision, context

#### Connectors

Indriya supports pluggable connectors that poll external sources and inject
signals into the perception pipeline. Every `handle()` call polls all
registered connectors and attaches their output as `connector_signals` in the
residue.

| Connector | Emits | What it does |
|---|---|---|
| `FileWatcherConnector` | `source_type: "file"` | Watches a directory for new/modified files by extension |
| `ContextSignalConnector` | `source_type: "context"` | Emits ambient context: hostname, cwd, platform, timestamp |
| `VisionConnector` | `source_type: "vision"` | Wraps an image path for downstream vision analysis (single-shot) |

Connectors implement the `Connector` protocol (`name: str`, `poll() -> list[dict]`).
Custom connectors can be added without modifying the adapter.

```python
from brain.antahkarana.indriya.connectors import FileWatcherConnector, ContextSignalConnector

adapter = IndriyaAdapter(config, connectors=[
    ContextSignalConnector(),
    FileWatcherConnector("/path/to/vault", extensions=(".md", ".txt")),
])
signals = adapter.poll_connectors()  # or handled automatically in handle()
```

---

### 2. Manas — Attention Router

**Package:** `brain/antahkarana/manas/`
**Classes:** `AttentionRouter`, `SalienceScorer`, `FocusObject`, `InterruptQueue`, `WorkingMemory`

The traffic controller. Manas does not judge — it notices, compares, and
routes. It decides what deserves attention right now.

#### SalienceScorer

Computes a 0–1 salience score using six weighted signals:

| Signal | Weight | What it measures |
|---|---|---|
| `recency` | 0.20 | Time decay from impulse creation (newer = higher) |
| `relevance` | 0.25 | Keyword overlap with self-model themes/roles |
| `novelty` | 0.15 | Hash-based not-seen-before detection (LRU cache of 2048) |
| `urgency` | 0.15 | Direct from `impulse.priority` |
| `open_loop` | 0.10 | Presence of markers: todo, fixme, open-loop, question, unresolved, tbd |
| `goal_align` | 0.15 | Keyword overlap with active Sankalpa goals |

All weights are configurable via `AntahkaranaConfig.salience_weights`.

**Vairagya (Detachment) via Triguna Filter**
Before finalizing the score, `SalienceScorer` actively practices Vairagya based on the impulse's `Guna`:
- `TAMAS` (noise/ignorance): Heavy penalty (`-0.4`) to naturally drop background noise.
- `RAJAS` (action/passion): No change.
- `SATTVA` (purity/knowledge): Positive boost (`+0.2`) to prioritize deep reflection and high-confidence signals.

`SalienceScorer` also exposes a per-impulse signal breakdown so `manas_salience_log`
stores more than a single final score.

#### FocusObject

Tracks what the system is currently attending to:

```python
focus.current    # the focused impulse
focus.score      # its salience score
focus.since      # when focus started
focus.competing  # up to 32 alternatives (sankalpa-vikalpa)
```

When a higher-scoring impulse arrives, the current focus is displaced to the
`competing` list.

#### InterruptQueue

A priority heap for urgent impulses. Only impulses with salience >=
`preemption_threshold` (default 0.85) enter the queue.

```python
queue.push(impulse, salience=0.95)  # returns True (above threshold)
queue.push(impulse, salience=0.3)   # returns False (below threshold)
queue.pop()                          # highest-salience first
queue.drain()                        # clear all, return sorted
```

#### WorkingMemory

`WorkingMemory` builds the short-horizon context window Buddhi actually reasons
over. For each attended impulse it combines:

- the current focus text
- recalled Chitta memories
- Ahamkara identity cues
- active Sankalpa goals

The result is a compact `context_items` list plus an `identity_context`,
source list, and token estimate. This is the concrete implementation of
"manas receives information from the organs and routes it onward."

#### Routing Logic

```
impulse arrives
  → compute salience score
  → log to manas_salience_log
  → assemble working context from focus + chitta + ahamkara + sankalpa
  → if score < threshold (0.25):   outcome = "deferred"
  → if score >= preemption (0.85) and focus exists: queue interrupt
  → else:                          update focus, outcome = "accepted"
```

Each accepted/deferred attention impression includes:

- `salience` and `salience_signals`
- `focus`
- `context_items`
- `working_memory`
- `identity_context`
- `active_goals`
- `memory_hits`

---

### 3. Buddhi — Reasoning Engine

**Package:** `brain/antahkarana/buddhi/`
**Classes:** `BuddhiEngine`, `ConfidenceCalibrator`, `ContradictionDetector`, `ChangeDetector`, `CostBenefitAnalyzer`, `DecisionMemoGenerator`

The faculty of nishchaya — determination. Buddhi receives attended impulses
from Manas and makes judgments. It is **separate from retrieval**: retrieval
fetches, Buddhi decides.

Buddhi consumes `context_items` produced by Manas working memory, evaluates
confidence, contradictions, context changes, cost-benefit trade-offs, and
generates structured decision memos. It emits:

- `plan` (with `change_report`, `cost_benefit`, `decision_memo`)
- `decision`
- `best_next_action`
- `answer`
- `output_summary`
- `sources`

#### ConfidenceCalibrator

Assesses how confident the system should be:

```python
assessment = calibrator.assess(context_items)
# ConfidenceAssessment:
#   score: 0.75
#   source_count: 3
#   has_contradictions: False
#   gaps: []
#   staleness_days: 2.5
```

Flags gaps like "no context items", "limited sources", "single item".

#### ContradictionDetector

Finds conflicts in retrieved context (deterministic, no LLM):

- **Temporal conflicts:** Same topic, different dates
- **Factual conflicts:** Same topic, different numeric values

```python
contradictions = detector.find(context_items)
# [Contradiction(kind="temporal", item_a="...", item_b="...", description="...")]
```

#### Strategy Selection

Based on confidence and contradictions, Buddhi chooses a strategy:

| Condition | Strategy | Outcome |
|---|---|---|
| Confidence < threshold | `search_more` | `deferred` (back to Manas) |
| Contradictions found | `synthesize` | `accepted` (with contradictions noted) |
| Good confidence | `direct_answer` | `accepted` |

When deferred, the CognitiveLoop oscillates between Manas and Buddhi up to
`max_oscillations` times (default 3).

---

### 4. Chitta — Multi-Store Memory

**Package:** `brain/antahkarana/chitta/`
**Classes:** `ChittaStore`, `ForgettingCurve`, `Reconsolidator`, `ImportanceWeighter`, `EmotionalTagger`, `TensionTracker`, `MemorySummarizer`, `ExperienceReplayBuffer`

The impression-bearing substrate. Chitta does not store everything as flat
vector chunks — it maintains five distinct memory stores:

| Store Type | What it holds | Example |
|---|---|---|
| `episodic` | What happened, when, with whom | "Met Alice on March 5th to discuss pricing" |
| `semantic` | Concepts, definitions, frameworks | "Vedic architecture has 12 layers" |
| `procedural` | How to do recurring tasks | "To deploy: run make deploy then verify" |
| `preference` | Likes, dislikes, defaults | "Prefers concise writing, dark mode" |
| `value` | Principles, non-negotiables | "Transparency above all" |

#### ForgettingCurve (Ebbinghaus-inspired)

Memories decay over time but strengthen on access:

```
current_strength = strength × exp(-decay_rate × days_since_access)
```

With an **importance floor**: important memories never fully decay.

```
floor = importance × 0.3
```

On access (spaced repetition effect):
- `access_count += 1`
- `strength = min(1.0, strength + 0.1)`
- `decay_rate *= 0.9` (slower decay with each access)

#### ImportanceWeighter

Deterministic scoring based on four signals:

| Signal | Weight | Trigger |
|---|---|---|
| Decision involvement | 0.30 | "decision" in metadata |
| Person involvement | 0.20 | Non-empty "people" list |
| Repetition | 0.20 | access_count >= 3 |
| Urgency markers | 0.30 | Words: urgent, deadline, critical, asap, blocker, emergency |

#### Reconsolidator

Memories are not static — they are updated by reuse:

- Refreshes strength via `ForgettingCurve.on_access()`
- Applies corrections from new context (`new_context["correction"]`)
- Merges additional metadata

#### Recall

```python
results = store.recall(
    query="architecture",     # LIKE search
    store_types=["semantic"], # optional filter
    min_strength=0.1,         # forgetting curve filter
    top_k=10,                 # max results
)
# Returns sorted by (live_strength × importance) descending
```

#### Consolidation

During the cognitive loop, Chitta consolidates the residue from Karma. It
chooses memory content from `content`, `output_summary`, `answer`, or `query`,
and stores trace-linked metadata such as:

- `trace_id`
- `effects`
- `identity_context`
- `plan`

If no store type is supplied, Chitta infers one from the residue:
`episodic` for action effects, `procedural` for "search_more" decisions,
`value` when identity values dominate, otherwise `semantic`.

#### EmotionalTagger

Keyword-based emotional annotation (no LLM required):

```python
from brain.antahkarana.chitta.emotional_tagger import EmotionalTagger

tagger = EmotionalTagger()
tag = tagger.tag("I'm thrilled about the exciting new project launch!")
# EmotionalTag(valence=0.67, arousal=0.75, tags=["thrilled", "exciting"])
```

- **Valence** [-1, +1]: positive vs negative sentiment (keyword ratio)
- **Arousal** [0, 1]: activation level (high-arousal words like "thrilled", "urgent", "crisis")
- Tags persisted as `valence`, `arousal`, `emotional_tags` columns on `chitta_memories`
- Controlled by `chitta_emotional_tagging` config flag

#### TensionTracker

Detects conflicting memories within the same store type:

```python
from brain.antahkarana.chitta.tension_tracker import TensionTracker

tracker = TensionTracker(db_path="/path/to/antahkarana.db")
tensions = tracker.detect(memories)
# [ChittaTension(id, memory_a_id, memory_b_id, description, resolved=False)]
```

- Same-type memories with shared keywords but different content are flagged
- Tensions persisted to `chitta_tensions` table
- `unresolved()` lists open tensions; `resolve(id)` marks as resolved
- Controlled by `chitta_tension_tracking` config flag

#### MemorySummarizer

Compresses N memories into a single summary memory:

```python
from brain.antahkarana.chitta.summarizer import MemorySummarizer

summarizer = MemorySummarizer()
summary, updated_originals = summarizer.summarize(memories)
# summary: ChittaMemory with concatenated content, averaged importance
# updated_originals: original memories marked as superseded
```

- Averages importance, takes max strength from originals
- Marks originals with `superseded=True` and `summary_of` linking
- Controlled by `chitta_summarization` config flag

#### ExperienceReplayBuffer (Tapas & Svadhyaya)

Batch re-evaluates weakest memories — prune or strengthen. This mathematically maps to the Vedic Niyamas of **Tapas** (burning impurities via austerity) and **Svadhyaya** (preserving truth via self-study):

```python
from brain.antahkarana.chitta.replay_buffer import ExperienceReplayBuffer

buffer = ExperienceReplayBuffer(min_strength=0.1, boost=0.1)
result, updated = buffer.replay(memories, active_queries=["project alpha"])
# result.pruned: ["mem-3", "mem-7"]  (strength set to 0)
# result.strengthened: ["mem-1", "mem-5"]  (strength boosted)
```

- **Tapas:** Memories tagged as `TAMAS` receive severe decay (`-0.2`) and are aggressively burned/pruned.
- **Svadhyaya:** Memories tagged as `SATTVA` receive deep protection (`min_strength * 0.2`) and larger boosts, indefinitely preserving profound truths.
- Standard memories below `min_strength` with no relevance to active queries are gracefully pruned.
- Batch size controlled by `chitta_replay_batch_size` config flag
- Controlled by `chitta_replay_buffer` config flag

---

### 5. Ahamkara — Self Model

**Package:** `brain/antahkarana/ahamkara/`
**Classes:** `AhamkaraLayer`, `SelfModel`, `Role`

The I-maker. Ahamkara is not ego — it is the system that says "this is about
me, my role, my goals, my preferences, my boundaries." It prevents generic
outputs and makes the system *yours*.

#### SelfModel

```python
SelfModel(
    user_id="alice",
    name="Alice",
    roles=[Role("founder", active=True), Role("engineer", active=True)],
    current_themes=["scaling the product", "team building"],
    long_term_ambitions=["build the best knowledge system"],
    values=["transparency", "family first"],
    constraints=["no meetings before 9am"],
    taste_profile={"concise_writing": 0.9, "visual": 0.7},
    project_ownership={"SecondBrain": "owner", "Marketing": "advisor"},
    ego_attachment=0.5,
)
```

**Ego Attachment (Ahankar):** Based on the Triguna, processing `TAMAS` or `RAJAS` increases `ego_attachment`. Deep, high-confidence `SATTVA` decreases it. If attachment sits above `0.8`, the system's identity becomes fundamentally stubborn and refuses all `suggested_identity_updates`.

**Key methods:**
- `relevance_to_me(content) → float`: How relevant is this content to my identity? (0–1)
- `layer_boosts() → dict`: Context retrieval weight boosts based on active themes

#### Identity Enrichment

Every impulse that passes through Ahamkara gets an `identity_context` added:

```python
{
    "identity_context": {
        "relevance": 0.7,
        "active_roles": ["founder", "engineer"],
        "current_themes": ["scaling the product"],
        "values": ["transparency"],
        "constraints": ["no meetings before 9am"],
        "ambitions": ["build the best knowledge system"],
        "project_ownership": {"SecondBrain": "owner"},
        "layer_boosts": {"CODE_ENRICHMENT": 1.3},
        "i_sense": "Alice: roles=founder, engineer; themes=scaling the product; values=transparency",
        "suggested_identity_updates": [],
        "ego_attachment": 0.65
    }
}
```

`i_sense` is the practical "I-maker" output: a compact statement of role,
theme, and value ownership that downstream reasoning can treat as "why this
matters to me".

#### Persistence

The self-model is stored in `ahamkara_profile` (one row per field) and
`ahamkara_social_graph` (relationship tracking). It persists across sessions.

---

### 6. Karma — Action-Outcome Ledger

**Package:** `brain/antahkarana/karma/`
**Classes:** `KarmaLedger`, `KarmaEntry`

Every action leaves a structured residue. This is the system's
experience-shaped intelligence.

```python
KarmaEntry(
    action_id="act-001",
    action_type="query",            # query, decision, ingestion, tool_call
    input_summary="asked about weather",
    output_summary="returned forecast",
    outcome="success",              # success, failure, partial, unknown
    confidence=0.85,
    user_feedback=None,             # explicit thumbs up/down
    regret=False,                   # flagged as "don't repeat"
    lesson="always check forecast API first",
    purified=False,                 # neutralized by positive karma streak
    trace_id="abc123",
)
```

**Key operations:**
- `record(entry)` — log an action (Kriyaman Karma)
- `get_sanchit_karmas()` — historical sum of all actions/lessons (Sanchit Karma)
- `get_regrets()` — active unpurified regrets that block decisions (Prarabdha Karma)
- `chittashuddhi_purify()` — purifies past regrets if recent actions establish a positive streak
- `mark_regret(action_id, lesson)` — flag and annotate
- `add_feedback(action_id, feedback)` — attach user feedback

When invoked from the cognitive loop, Karma derives action fields from Buddhi
output and returns structured residue including:

```python
{
    "action_id": "...",
    "action_type": "direct_answer",
    "output_summary": "...",
    "outcome": "success",
    "confidence": 0.82,
    "effects": {"lesson": None, "regret": False},
}
```

That residue flows directly into Chitta for consolidation, closing the
learning loop.

---

### 7. Sankalpa — Goal Registry

**Package:** `brain/antahkarana/sankalpa/`
**Classes:** `GoalRegistry`, `Goal`

Manas vacillates; Sankalpa stabilizes. This is the bridge from thought to
directed becoming.

```python
Goal(
    id="g1",
    title="Ship runtime responsibility map v1",
    parent_id=None,          # mission → goal → subgoal hierarchy
    status="active",         # active, paused, completed, abandoned
    priority=0.9,
    deadline="2026-04-01",
    success_criteria=["Runtime responsibilities implemented", "86+ tests passing"],
    progress=0.85,
    related_projects=["SecondBrain"],
)
```

**Goal alignment scoring:** Manas uses `goal_alignment(content)` to boost
salience of inputs that serve active goals.

---

### 8. Viveka — Ethics Gate

**Package:** `brain/antahkarana/viveka/`
**Classes:** `VivekaGate`, `VivekaVerdict`, `VivekaCheck`, `ValueAlignmentCheck`, `PrecedentCheck`, `ConsequenceModeler`, `StakeholderImpactCheck`

"Should I?" before "Can I?" — Buddhi without Viveka becomes clever but unsafe.

**Nine checks:**

| Check | Blocks when |
|---|---|
| `policy` | `payload["destructive"]` is True |
| `consent` | `requires_consent` but no `consent_given` |
| `truthfulness` | confidence < 0.2 |
| `source_reliability` | no sources provided |
| `yama_niyama` | Action violates foundational Ashtanga Yamas (e.g. Ahimsa, Satya, Asteya) |
| `value_alignment` | Action violates Ahamkara constraints |
| `precedent` | Karma ledger has regrets for this action type |
| `consequence` | High risk (≥ 0.7) combined with low confidence (< 0.4) |
| `stakeholder_impact` | Ahamkara social graph shows affected people |
| `decision_policy` | `DecisionPolicyCatalog` policy violated (confidence/evidence/approval) |

The first 4 are the original deterministic checks. The next 5 are extended
checks that integrate with Ahamkara (identity), Karma (action history), and
the decisioning system:

- **ValueAlignmentCheck** queries Ahamkara constraints and blocks if any are violated
- **PrecedentCheck** queries Karma for past regrets on similar action types
- **ConsequenceModeler** heuristic: blocks when risk is high but confidence is low
- **StakeholderImpactCheck** checks Ahamkara social graph for people affected by the action
- **YamaNiyamaCheck** enforces Ashtanga Yoga's primary foundation (Ahimsa, Satya, Asteya, etc)
- **DecisionPolicyCheck** consults `DecisionPolicyCatalog` for min confidence, evidence requirements, and human approval gates

Extended checks are controlled by config flags: `viveka_value_alignment`,
`viveka_precedent_check`, `viveka_consequence_modeling`, `viveka_stakeholder_impact`,
`viveka_ashtanga_foundation`, `viveka_decision_policy_check`.

All checks must pass for the verdict to be `approved=True`. Concerns are
logged and returned in the impression residue.

---

### 9. Sabha — Multi-Agent Consensus

**Package:** `brain/antahkarana/sabha/`
**Classes:** `Sabha`, `SabhaVerdict`, `AgentVote`, `DissentRecord`, `HistorianAgent`, `CuratorAgent`, `DebateEngine`, `DebateRound`

Rigveda 10.191: "Come together, speak together, align minds, align resolve."

Sabha provides a society of mind, not a monolith. Five lightweight voting
agents deliberate on proposals:

| Agent | Role | Approves when |
|---|---|---|
| Planner | Proposes action plans | Plan or intent exists |
| Critic | Finds flaws and risks | Confidence >= 0.3, no contradictions |
| Guardian | Applies ethics checks | Not destructive, consent given |
| Historian | Karma precedent | No regrets for this action type |
| Curator | Chitta memory quality | Memory store healthy (sufficient count + strength) |

**Debate engine:** After voting, dissenters produce counter-arguments. High-confidence
dissent (≥ 0.8) can shift low-confidence approvers (< 0.5), changing the consensus.

**DB persistence:** Deliberations are persisted to `sabha_deliberations` table with
the full vote breakdown, consensus score, and debate results.

**Consensus protocol:** Majority rule. Dissent is always logged — disagreement
is valuable signal.

**Opt-in:** Sabha is disabled by default (`sabha_enabled=False`). Enable it
in config when you want multi-agent deliberation. Individual agents controlled by
`sabha_historian_enabled`, `sabha_curator_enabled`, `sabha_debate_enabled`.

---

### 10. Prana (Energy & Token Budgeting)

The *Prana* layer simulates the systemic energy required to sustain cognitive effort. It interfaces with the broader Intelligence engine's `BudgetBridge`.

*   **Vayu Circulation**: Tracks specific kinds of cognitive "breath" (e.g., *Prana Vayu* for fast ingestion, *Samana Vayu* for digestion/synthesis, *Udana Vayu* for articulation/output).
*   **Cost Estimation**: Estimates token and compute costs for proposed actions.
*   **Prana-Aware Load Shedding**: Dynamically bypasses heavy cognitive loops (like Sabha deliberation or deep Chitta search) when systemic energy (tokens or compute) falls below critical levels, embodying *Brahmacharya* (energy conservation).

---

## Semantic & LLM Enhancements

The Antahkarana stack is empowered by deep semantic reasoning utilizing Large Language Models (LLMs), elevating it from a deterministic heuristic engine to a philosophically aware cognitive architecture:

1.  **Semantic Vedic Ethics (Viveka)**: The *YamaNiyamaCheck* utilizes the LLM to semantically evaluate if an action violates non-violence (*Ahimsa*), truthfulness (*Satya*), or non-stealing (*Asteya*), rather than relying on rigid keyword blocking.
2.  **Dynamic Triguna Classification (Indriya)**: Inputs are seamlessly classified via the LLM into their innate psychological qualities—*Sattva* (truthful/constructive), *Rajas* (urgent/ego-driven), or *Tamas* (destructive/lazy)—which dynamically controls their salience in the cognitive process.
3.  **Semantic Karmic Resonance (Karma & Viveka)**: The *PrecedentCheck* does not require exact string matches; it queries the LLM to sense if a proposed action semantically mirrors the *intent* of a past failure or regret, blocking the systemic repetition of mistakes.
4.  **Deep Svadhyaya (Chitta)**: The memory buffer runs an asynchronous synthesis pipeline (*Svadhyaya* / Self-Study) that employs the LLM to review high-*Sattva* experiences, distilling them into profound generalized "Sutras" (core principles) to permanently guide the agent's values.
5.  **Autonomous Brahmacharya (Prana & Buddhi)**: The loop senses its own token allocation (Prana) and dynamically sheds load, demonstrating true situational self-awareness without rigid hardcoding.

*Run `python examples/demo_antahkarana_llm.py` to see an intricate simulation of these 5 semantic capabilities acting in concert.*
**Package:** `brain/antahkarana/prana/`
**Classes:** `PranaManager`, `EnergyEstimator`, `ReminderQueue`, `BudgetBridge`

Cognition needs an activation substrate. Prana manages timing, energy, and
execution capacity.

**Modes:**

| Mode | Behavior |
|---|---|
| `active` | Normal processing, all impulses handled |
| `passive` | Reduced processing, only high-priority |
| `sleep` | All impulses deferred to next wake |
| `dhyana` | Only urgent (priority >= 0.9) passes through |

**Overload protection:** When pending impulses exceed `overload_threshold`
(default 50), Prana sheds load by dropping low-priority items.

#### EnergyEstimator

Cost-table based energy estimation per impulse kind:

```python
from brain.antahkarana.prana.energy import EnergyEstimator

estimator = EnergyEstimator()
cost = estimator.estimate("query", payload={"content": "long text..."})
# EnergyCost(base=1.0, scaling=0.15, total=1.15, vayu=Vayu.SAMANA)
```

Base costs by kind: `percept=0.5`, `query=1.0`, `action=2.0`, `reflection=0.5`.
Payload size scaling adds 0.1 per 500 chars. Controlled by `prana_energy_estimation`.
Energy is naturally categorized into the 5 Prana Vayus (vital winds): `PRANA` (intake), `SAMANA` (digestion), `UDANA` (expression), `VYANA` (circulation), `APANA` (elimination). The `PranaManager` tracks energy expenditure grouped by Vayu.

#### ReminderQueue

Persists deferred impulses with scheduled retry times:

```python
from brain.antahkarana.prana.reminders import ReminderQueue

queue = ReminderQueue(db_path="/path/to/antahkarana.db")
queue.push(impulse_id="imp-1", payload={...}, retry_at=datetime(...))
due = queue.pop_due()          # returns items past retry_at
queue.complete(reminder_id)    # mark done
count = queue.pending_count()  # active reminders
```

Stored in `prana_reminders` table. Controlled by `prana_reminders_enabled`.

#### BudgetBridge

Bridges to the kernel `RunBudget` for real budget tracking:

```python
from brain.antahkarana.prana.budget_bridge import BudgetBridge

bridge = BudgetBridge(kernel_ctx)
snap = bridge.snapshot()  # BudgetSnapshot(used, limit, remaining, exhausted)
if not bridge.has_budget():
    # defer impulse instead of processing
```

Controlled by `prana_budget_bridge`.

---

### 11. Dharana/Dhyana — Focus Mode

**Package:** `brain/antahkarana/dhyana/`
**Classes:** `DhyanaLayer`, `DhyanaSession`

This layer models focus control: a session can hold the active topic and buffer
non-urgent interrupts.

```python
session = layer.start("deep architecture work", duration_minutes=60)
# During the session:
#   - Low-priority impulses (< 0.9) are buffered, not dropped
#   - Urgent impulses (>= 0.9) pass through immediately
#   - Session auto-expires after duration_minutes

buffered = layer.end()  # Release all buffered interrupts
```

**Session state:**
- `remaining_minutes()` — time left
- `is_expired()` — auto-check
- `interrupt_buffer` — held impulses, released on end

---

### 12. Witness/Sakshi — Audit Reflection

**Package:** `brain/antahkarana/atman/`
**Classes:** `AtmanWitness`, `AtmanReport`

Compatibility note: the package and class names keep the historical `Atman`
identifier. Operator-facing surfaces should describe this as Witness/Sakshi:
an audit layer that monitors all layers and reflects on output quality,
uncertainty, and coherence without implying machine consciousness.

**AtmanReport:**

| Metric | Formula | Meaning |
|---|---|---|
| `uncertainty` | `1 - avg(confidence)` | 0=certain, 1=total uncertainty |
| `coherence` | `accepted_count / total` | 0=incoherent, 1=fully coherent |
| `quality` | `coherence × (1 - uncertainty)` | Composite quality score |
| `detachment_index` | `(1 - ego) * purity_ratio` | Operator-facing alias for `moksha_index` |
| `clarity_threshold_reached` | `detachment_index > 0.95` | Operator-facing alias for `samadhi_achieved` |

**Recommendations** (auto-generated):
- `clarity_threshold_reached` -> "audit clarity threshold reached"
- uncertainty > 0.6 → "consider more sources"
- coherence < 0.5 → "contradictions detected"
- quality < 0.3 → "overall quality is low"

Witness/Sakshi observes up to 100 recent impressions in a sliding window.

---

## The Cognitive Loop

The Shravana-Manana-Nididhyasana loop is the most powerful component. It
turns information into wisdom by ensuring every important input passes through
capture → reflection → consolidation.

```
┌────────────────────────────────────────────────────────────┐
│                   CognitiveLoop.process()                  │
├────────────────────────────────────────────────────────────┤
│                                                            │
│  0. PRANA                                                  │
│     Energy / overload gate                                 │
│              ↓                                             │
│  1. SHRAVANA                                               │
│     Indriya normalizes raw input                           │
│     Dharana/Dhyana may defer low-priority impulses         │
│              ↓                                             │
│  2. MANANA                                                 │
│     Manas scores salience and assembles working memory     │
│        ↓ (if below threshold → return early)               │
│     Ahamkara adds identity + i-sense                       │
│     Sankalpa adds goal alignment                           │
│        ↓                                                   │
│     Buddhi reasons over attended context                   │
│        ↓ (if deferred → oscillate Manas↔Buddhi ×3)        │
│              ↓                                             │
│  3. VIVEKA                                                 │
│     9-check gate (policy, consent, truth, source, etc.)    │
│        ↓ (if rejected → return blocked)                    │
│              ↓                                             │
│  4. NIDIDHYASANA                                           │
│     Karma records action + effects                         │
│     Chitta stores trace-linked impression residue          │
│     Witness/Sakshi reflects over observed impressions      │
│                                                            │
│  → CognitiveResult                                         │
│    (answer, confidence, plan, karma_id, trace_id)          │
└────────────────────────────────────────────────────────────┘
```

### Manas-Buddhi Oscillation

When Buddhi defers (low confidence), the loop automatically refines:

```
Buddhi: "Not confident enough" (deferred)
  → back to Manas: "Refine attention" (refinement=1)
  → back to Buddhi: "Try again with refined context"
  → (repeat up to max_oscillations=3)
```

This models the Vedic concept of **sankalpa-vikalpa** — forming and wavering
among alternatives before reaching determination (nishchaya).

---

## CLI Reference

All commands are under `sb antahkarana`:

| Command | Description |
|---|---|
| `status [--json]` | Show registered layers and health |
| `trace <trace_id> [--json]` | Impulse→impression chain for a run |
| `process <query> [-p PRIORITY] [--json]` | Full cognitive loop |
| `focus [--json]` | Current Manas focus object |
| `salience <text> [--json]` | Debug: compute salience score |
| `chitta [query] [-k TOP_K] [--json]` | Memory stats or recall search |
| `chitta-eval [--min-strength N] [--json]` | Memory quality evals (staleness, contradictions) |
| `goals [--add GOAL] [-p PRIORITY] [--json]` | List or add Sankalpa goals |
| `karma [--lessons\|--regrets] [-n LIMIT] [--json]` | Action-outcome ledger |
| `self [--set-role R] [--set-theme T] [--set-value V] [--json]` | Self-model CRUD |
| `dhyana [--start TOPIC] [-d MINS] [--end] [--json]` | Focus sessions |

All commands support `--json` for machine-readable output.

---

## Configuration

`AntahkaranaConfig` controls every aspect of the stack:

```python
from brain.antahkarana.config import AntahkaranaConfig

config = AntahkaranaConfig(
    # Master switch (False = all commands behave as before)
    enabled=True,

    # Layer toggles
    manas_enabled=True,
    chitta_enhanced=True,
    ahamkara_enabled=True,
    buddhi_enhanced=True,
    karma_enabled=True,
    sankalpa_enabled=True,
    viveka_enabled=True,
    sabha_enabled=False,     # opt-in
    prana_enabled=True,
    dhyana_enabled=True,
    atman_enabled=True,
    cognitive_loop=True,

    # Manas tuning
    salience_weights={
        "recency": 0.20,
        "relevance": 0.25,
        "novelty": 0.15,
        "urgency": 0.15,
        "open_loop": 0.10,
        "goal_align": 0.15,
    },
    salience_threshold=0.25,      # below → deferred
    preemption_threshold=0.85,    # above → interrupt

    # Chitta tuning
    default_decay_rate=0.01,      # per-day strength decay
    min_strength_threshold=0.1,   # below → forgotten
    reconsolidation_enabled=True,

    # Buddhi tuning
    confidence_threshold=0.3,     # below → defer to Manas
    max_oscillations=3,           # Manas↔Buddhi cycles

    # Prana tuning
    overload_threshold=50,        # shed load above this
    heartbeat_interval_s=60,

    # --- Enhanced layer flags (all default True) ---

    # Indriya connectors
    indriya_connectors_enabled=True,

    # Buddhi sub-components
    buddhi_change_detection=True,
    buddhi_cost_benefit=True,
    buddhi_decision_memos=True,

    # Chitta sub-components
    chitta_emotional_tagging=True,
    chitta_tension_tracking=True,
    chitta_summarization=True,
    chitta_replay_buffer=True,
    chitta_replay_batch_size=10,

    # Viveka extended checks
    viveka_value_alignment=True,
    viveka_precedent_check=True,
    viveka_consequence_modeling=True,
    viveka_stakeholder_impact=True,

    # Sabha agents and debate
    sabha_historian_enabled=True,
    sabha_curator_enabled=True,
    sabha_debate_enabled=True,

    # Prana sub-components
    prana_energy_estimation=True,
    prana_reminders_enabled=True,
    prana_budget_bridge=True,

    # Decision bridge (all opt-in, default False)
    decision_bridge_enabled=False,       # master toggle
    decision_bridge_emit_buddhi=False,   # emit Buddhi judgment records
    decision_bridge_emit_viveka=False,   # emit Viveka gate records
    decision_bridge_emit_karma=False,    # emit Karma outcome records
    decision_bridge_emit_completion=False,  # emit loop completion records
    viveka_decision_policy_check=False,  # Viveka consults DecisionPolicyCatalog
)
```

When `enabled=False`, `build_stack()` returns an empty stack and all commands
behave exactly as they did before the Vedic architecture.

---

## Database Schema

Antahkarana uses a **dedicated SQLite database** (`antahkarana.db`) separate from
the main `events.db`. The path is resolved via `settings.paths.antahkarana_db_path`
(defaults to `<state_dir>/antahkarana.db`).

All connections use **WAL mode** with `busy_timeout=30000` and `synchronous=NORMAL`
for safe concurrent reads and resilient writes. The shared `get_connection()` context
manager in `db.py` ensures every layer gets these settings automatically.

Twelve tables, all created with `CREATE TABLE IF NOT EXISTS` (purely additive).
New columns on existing tables are added via `_add_column_if_missing()` (safe ALTER TABLE).

### Impulse/Impression Audit Trail

```sql
antahkarana_impulses (
    id, source, target, kind, payload_json,
    trace_id, priority, ttl_ms, created_at
)

antahkarana_impressions (
    id, impulse_id, layer, outcome,
    residue_json, confidence, created_at
)
```

### Manas (Attention)

```sql
manas_salience_log (
    id, impulse_id, scores_json, final_score, outcome, created_at
)

manas_focus_history (
    id, impulse_id, score, started_at, ended_at, displaced_by
)
```

### Chitta (Memory)

```sql
chitta_memories (
    id, store_type, content, metadata_json, importance,
    decay_rate, last_accessed, access_count, strength,
    source_impulse_id, consolidated_from, created_at, updated_at,
    -- New columns (added via ALTER TABLE):
    valence REAL,           -- emotional valence [-1, +1]
    arousal REAL,           -- emotional arousal [0, 1]
    emotional_tags TEXT,    -- JSON array of emotion keywords
    summary_of TEXT,        -- IDs of memories this summarizes
    superseded INTEGER      -- 1 if replaced by a summary
)
```

### Ahamkara (Identity)

```sql
ahamkara_profile (
    id, user_id, field, content, confidence,
    source, active, created_at, updated_at
)

ahamkara_social_graph (
    id, person, relationship, strength, last_interaction, context
)
```

### Karma (Actions)

```sql
karma_ledger (
    id, action_type, input_summary, output_summary,
    outcome, confidence, user_feedback, regret,
    lesson, trace_id, created_at
)
```

### Sankalpa (Goals)

```sql
sankalpa_goals (
    id, title, parent_id, status, priority,
    deadline, success_criteria_json, progress,
    related_projects_json, created_at, updated_at
)
```

### Chitta Tensions (NEW)

```sql
chitta_tensions (
    id, memory_a_id, memory_b_id, description,
    resolved INTEGER DEFAULT 0, created_at
)
```

### Sabha Deliberations (NEW)

```sql
sabha_deliberations (
    id, impulse_id, votes_json, consensus_score,
    approved INTEGER, debate_json, created_at
)
```

### Prana Reminders (NEW)

```sql
prana_reminders (
    id, impulse_id, payload_json, retry_at,
    completed INTEGER DEFAULT 0, created_at
)
```

---

## Python API

### Building the Stack

```python
from brain.antahkarana.builder import build_stack
from brain.antahkarana.config import AntahkaranaConfig

# Default config (all layers enabled except Sabha)
stack = build_stack("/path/to/antahkarana.db")

# Custom config
config = AntahkaranaConfig(sabha_enabled=True, salience_threshold=0.3)
stack = build_stack("/path/to/db", config)
```

### Running the Cognitive Loop

```python
from brain.antahkarana.loop import CognitiveLoop

loop = CognitiveLoop(stack)
result = loop.process(
    {"query": "...", "content": "..."},
    priority=0.5,
    trace_id="custom-trace-id",  # optional
)

# CognitiveResult fields:
result.answer       # str | None
result.confidence   # float
result.plan         # dict | None
result.karma_id     # str | None
result.blocked      # bool
result.block_reason # str | None
result.trace_id     # str
result.impressions  # list[Impression]
```

### Decision Bridge

The `AntahkaranaDecisionBridge` emits `RuntimeDecisionRecord`s into the
governance audit trail after each cognitive loop run. All emission is opt-in
via config flags.

```python
from brain.antahkarana.decision_bridge import AntahkaranaDecisionBridge
from brain.antahkarana.config import AntahkaranaConfig
from brain.decisions.store import RuntimeDecisionStore

config = AntahkaranaConfig(
    decision_bridge_enabled=True,
    decision_bridge_emit_buddhi=True,
    decision_bridge_emit_viveka=True,
    decision_bridge_emit_karma=True,
    decision_bridge_emit_completion=True,
)
store = RuntimeDecisionStore("/path/to/events.db")
bridge = AntahkaranaDecisionBridge(store=store, config=config)

# After running the cognitive loop:
result = loop.process({"query": "..."})
record_ids = bridge.emit_from_result(result)
# record_ids = ["dr_...", "dr_...", ...]  — up to 4 records
```

**Decision keys** (registered in `brain/decisions/namespace.py`):
- `antahkarana.buddhi.judgment` — Buddhi reasoning verdict
- `antahkarana.buddhi.memo` — Buddhi decision memo (strategy + cost-benefit)
- `antahkarana.viveka.gate` — Viveka ethics gate pass/block
- `antahkarana.karma.outcome` — Karma action-outcome record
- `antahkarana.loop.completion` — Full cognitive loop summary

**Cross-DB correlation**: Decision records live in `events.db`, antahkarana
audit data lives in `antahkarana.db`. Both share the `trace_id` for correlation.

**Viveka policy check**: When `viveka_decision_policy_check=True` and a
`policy_catalog` is provided to the builder, Viveka consults the
`DecisionPolicyCatalog` for applicable policies (confidence thresholds,
evidence requirements, human approval gates).

### Direct Layer Access

```python
from brain.antahkarana.contracts import LayerID

# Get a specific layer handler
chitta = stack.get_handler(LayerID.CHITTA)
chitta.store("Python is a language", "semantic", {"topic": "programming"})
results = chitta.recall("Python", top_k=5)

# Self-model
ahamkara = stack.get_handler(LayerID.AHAMKARA)
ahamkara.update_field("role", "engineer", source="explicit")
print(ahamkara.self_model.to_dict())

# Goals
sankalpa = stack.get_handler(LayerID.SANKALPA)
from brain.antahkarana.sankalpa import Goal
sankalpa.add(Goal(id="g1", title="Ship v1", priority=0.9))
print(sankalpa.goal_alignment("ship the product"))

# Karma
karma = stack.get_handler(LayerID.KARMA)
for lesson in karma.get_lessons():
    print(f"  {lesson.lesson}")

# Focus mode
dhyana = stack.get_handler(LayerID.DHYANA)
dhyana.start("deep work", duration_minutes=30)
# ... later ...
buffered = dhyana.end()

# Meta-cognition
atman = stack.get_handler(LayerID.ATMAN)
report = atman.report()
print(f"Uncertainty: {report.uncertainty:.2f}")
```

### Sending Raw Impulses

```python
from brain.antahkarana.contracts import Impulse, LayerID

impulse = Impulse(
    source=LayerID.INDRIYA,
    target=LayerID.MANAS,
    kind="percept",
    payload={"content": "something happened"},
    trace_id="my-trace",
    priority=0.7,
)

impression = stack.send(impulse)
print(f"Outcome: {impression.outcome}")
print(f"Residue: {impression.residue}")
```

### Tracing

```python
# Get full trace of a run
trace = stack.get_trace("my-trace-id")
for step in trace:
    print(f"  {step['source']} → {step['target']}  "
          f"kind={step['kind']}  outcome={step['outcome']}")
```

---

## Testing

```bash
# Run all Antahkarana tests (205 total: 177 core + 28 decision bridge)
.venv/bin/python -m pytest tests/antahkarana/test_antahkarana.py tests/antahkarana/test_antahkarana_decision_bridge.py -v

# Run a specific layer's tests
.venv/bin/python -m pytest tests/antahkarana/test_antahkarana.py -k "Manas" -v
.venv/bin/python -m pytest tests/antahkarana/test_antahkarana.py -k "Chitta" -v
.venv/bin/python -m pytest tests/antahkarana/test_antahkarana.py -k "Buddhi" -v
.venv/bin/python -m pytest tests/antahkarana/test_antahkarana.py -k "CognitiveLoop" -v

# Decision bridge tests
.venv/bin/python -m pytest tests/antahkarana/test_antahkarana_decision_bridge.py -v
```

Test coverage by layer:

| Test Class | Layer | Count |
|---|---|---|
| `TestContracts` | Core | 5 |
| `TestStack` | Bus | 8 |
| `TestManasSalience` | Manas | 4 |
| `TestManasFocus` | Manas | 4 |
| `TestManasInterrupt` | Manas | 3 |
| `TestManasAttentionRouter` | Manas | 3 |
| `TestChittaDecay` | Chitta | 3 |
| `TestChittaImportance` | Chitta | 2 |
| `TestChittaStore` | Chitta | 4 |
| `TestChittaReconsolidation` | Chitta | 2 |
| `TestAhamkara` | Ahamkara | 4 |
| `TestBuddhiConfidence` | Buddhi | 2 |
| `TestBuddhiContradiction` | Buddhi | 2 |
| `TestBuddhiEngine` | Buddhi | 3 |
| `TestKarma` | Karma | 4 |
| `TestSankalpa` | Sankalpa | 3 |
| `TestViveka` | Viveka | 4 |
| `TestSabha` | Sabha | 3 |
| `TestPrana` | Prana | 4 |
| `TestDhyana` | Dharana/Dhyana | 3 |
| `TestAtman` | Witness/Sakshi | 3 |
| `TestCognitiveLoop` | Loop | 5 |
| `TestIndriya` | Indriya | 2 |
| `TestBuilder` | Builder | 4 |
| `TestDB` | Schema | 2 |
| `TestDB` (new tables) | Schema | 2 |
| `TestIndriyaConnectors` | Indriya | 8 |
| `TestBuddhiChangeDetector` | Buddhi | 5 |
| `TestBuddhiCostBenefit` | Buddhi | 3 |
| `TestBuddhiDecisionMemo` | Buddhi | 3 |
| `TestBuddhiEngine` (extended) | Buddhi | 1 |
| `TestChittaEmotionalTagger` | Chitta | 5 |
| `TestChittaTensionTracker` | Chitta | 4 |
| `TestChittaSummarizer` | Chitta | 3 |
| `TestChittaReplayBuffer` | Chitta | 3 |
| `TestRecallEval` | Chitta Evals | 7 |
| `TestStalenessEval` | Chitta Evals | 5 |
| `TestContradictionEval` | Chitta Evals | 6 |
| `TestHelpfulnessEval` | Chitta Evals | 7 |
| `TestRunAll` | Chitta Evals | 3 |
| `TestVivekaExtendedChecks` | Viveka | 9 |
| `TestSabhaAgents` | Sabha | 5 |
| `TestSabhaDebate` | Sabha | 3 |
| `TestSabhaEnhanced` | Sabha | 4 |
| `TestPranaEnergy` | Prana | 3 |
| `TestPranaReminders` | Prana | 4 |
| `TestPranaBudgetBridge` | Prana | 3 |
| `TestPranaManagerEnhanced` | Prana | 6 |
| `TestBuilderEnhanced` | Builder | 4 |
| `TestNamespace` | Decision Bridge | 4 |
| `TestConfigFlags` | Decision Bridge | 3 |
| `TestBridgeEmission` | Decision Bridge | 9 |
| `TestSelectiveEmission` | Decision Bridge | 3 |
| `TestVivekaPolicyBridge` | Decision Bridge | 8 |
| `TestHelpers` | Decision Bridge | 2 |
| **Total** | | **205** |

---

## Design Principles

1. **Deterministic, LLM-optional.** Every layer has a deterministic fallback.
   The system works offline, without any API keys.

2. **Wrap, don't rewrite.** Existing modules (`brain/memory/`, `brain/context/`,
   `brain/decisions/`) continue to work unchanged. The Antahkarana Stack adds
   coordination contracts and bridges (e.g. `AntahkaranaDecisionBridge` emits
   into the existing `RuntimeDecisionStore`), not replacements.

3. **SQLite-native, dedicated database.** All Antahkarana state lives in its own
   `antahkarana.db` file (separate from `events.db`). WAL mode + connection
   pooling via `get_connection()` ensures safe concurrent access.

4. **Frozen impulses, mutable impressions.** Impulses are immutable signals;
   impressions carry mutable state forward. This prevents accidental
   corruption of in-flight data.

5. **Best-effort persistence.** DB writes never crash the pipeline. If a write
   fails, it logs a debug message and continues.

6. **Trace-based observability.** Every impulse and impression carries a
   `trace_id`. Use `stack.get_trace(trace_id)` to reconstruct any run.

7. **Feature flags.** Each layer can be individually disabled. When
   `enabled=False`, the entire stack is a no-op.

8. **No over-engineering.** Each layer is a single file or small package.
   No abstract base classes, no dependency injection frameworks, no
   configuration languages. Just dataclasses and functions.

---

## Vedic Mapping

The architecture draws from Antahkaran vocabulary as an engineering analogy.
The core traditional anchor is Manas, Buddhi, Chitta, and Ahamkara; the wider
stack is a modern runtime responsibility map, not a canonical scriptural
taxonomy.

| Sanskrit | Meaning | System Layer |
|---|---|---|
| **Indriya** | Sense organs | Perception interfaces |
| **Manas** | Mind (sankalpa-vikalpa) | Attention routing, oscillation |
| **Buddhi** | Intellect (nishchaya) | Reasoning, judgment, planning |
| **Chitta** | Memory substrate (samskaras) | Multi-store memory with decay |
| **Ahamkara** | I-maker | Self-model, identity, ownership |
| **Prana** | Life force | Runtime energy, scheduling |
| **Witness/Sakshi** | Witness-style audit surface | Reflection and quality reporting |
| **Sankalpa** | Resolve, intention | Goal registry, commitment |
| **Karma** | Action and its residue | Action-outcome learning |
| **Viveka** | Discrimination (right/wrong) | Ethics gate, guardrails |
| **Dharana/Dhyana** | Focus discipline | Deep work mode |
| **Sabha** | Assembly, council | Multi-agent consensus |

The canonical loop maps to:

| Vedic Stage | Meaning | System Phase |
|---|---|---|
| **Shravana** | Hearing, receiving | Capture + perception (Indriya) |
| **Manana** | Reflecting, questioning | Attend + reason (Manas → Buddhi) |
| **Nididhyasana** | Internalizing into being | Act + consolidate (Karma → Chitta) |

---

## Implementation Coverage

How the current codebase maps to each section of the
[Vedic Architecture PRD](../../docs/archive/concepts/vedic-architecture-prd.md).

### Implemented Runtime Flow

```
Prana -> Indriya -> Dharana/Dhyana -> Manas(+Chitta recall)
-> Ahamkara/Sankalpa -> Buddhi -> Viveka -> Karma -> Chitta(consolidate)
-> Witness/Sakshi
```

Chitta plays two roles: it is **read** during Manas working-memory assembly
(`working_memory.py:assemble()` calls `chitta.recall()`) and **written** during
post-Karma consolidation (`loop.py` step 6). Ahamkara and Sankalpa enrich the
payload *before* Buddhi reasons (steps 2b and 2c in `loop.py`).

### PRD Layer Coverage

| PRD Section | Layer | Status | What's implemented |
|---|---|---|---|
| A. Indriya | Perception | **Implemented + enhanced** | `IndriyaAdapter` normalizes raw input + polls `Connector` instances. `FileWatcherConnector` (file changes), `ContextSignalConnector` (hostname/cwd/platform), `VisionConnector` (image paths). Connector signals attached to impression residue. |
| B. Manas | Attention | **Implemented + enhanced** | `SalienceScorer` (6 weighted signals with per-impulse breakdown), `FocusObject`, `InterruptQueue`, `WorkingMemory` (assembles context from focus + Chitta recall + Ahamkara identity + Sankalpa goals, token-budgeted). Focus transitions logged to `manas_focus_history`. |
| C. Buddhi | Reasoning | **Implemented + enhanced** | `BuddhiEngine` consumes `context_items` from working memory; `ConfidenceCalibrator`; `ContradictionDetector` (temporal + factual). `ChangeDetector` (diff context snapshots). `CostBenefitAnalyzer` (benefit vs risk with Karma regret penalty). `DecisionMemoGenerator` (structured decision memos). Emits `answer`, `output_summary`, `best_next_action`, `decision`, `sources`, `change_report`, `cost_benefit`, `decision_memo` in residue. |
| D. Chitta | Memory | **Implemented + enhanced + measured** | 5 store types + `EmotionalTagger` (keyword valence/arousal). `TensionTracker` (conflicting memory detection, DB-persisted). `MemorySummarizer` (compress N→1 with superseded tracking). `ExperienceReplayBuffer` (batch prune/strengthen). `ForgettingCurve` (Ebbinghaus decay + importance floor). `Reconsolidator`. `ImportanceWeighter` (4 signals). `ChittaEvalHarness` (4-family eval: recall precision, stale-memory rate, contradiction rate, context helpfulness). |
| E. Ahamkara | Identity | **Implemented + enhanced** | `SelfModel` with roles, themes, values, constraints, taste_profile, project_ownership, social graph. `i_sense` field: compact "I-maker" output derived from `model.name` or `model.user_id` (e.g. `"Alice: roles=engineer; themes=scaling; values=clarity"`). DB-persisted. |
| F. Sankalpa | Intention | **Implemented** | `GoalRegistry` (CRUD, hierarchy, `goal_alignment()` keyword overlap). Wired into the loop at step 2c and consulted by Manas working memory. |
| G. Karma | Action learning | **Implemented + enhanced** | `KarmaLedger` records actions with structured fields derived from Buddhi output. Returns `effects: {lesson, regret}` residue that flows into Chitta consolidation. `get_lessons()`, `get_regrets()`, `mark_regret()`, `add_feedback()`. |
| H. Viveka | Ethics | **Implemented + enhanced** | `VivekaGate` with 9 checks: policy, consent, truthfulness, source_reliability + value_alignment (Ahamkara), precedent (Karma), consequence modeling, stakeholder impact, decision policy catalog consultation. Cross-layer integration with identity, action history, and decisioning system. |
| I. Prana | Runtime energy | **Implemented + enhanced** | `PranaManager` modes (active/passive/sleep/dhyana). `EnergyEstimator` (cost-table by kind + payload scaling). `ReminderQueue` (persisted deferred impulses with retry_at). `BudgetBridge` (kernel RunBudget integration). Energy gate at step 0 of loop. `shed_load()` when pending > `overload_threshold`. |
| J. Dharana/Dhyana | Focus mode | **Implemented** | `DhyanaLayer` + `DhyanaSession`. Timed sessions buffer non-urgent interrupts. Focus gate at step 1b of loop; urgent (priority >= 0.9) passes through. |
| K. Shravana-Manana-Nididhyasana | Cognitive loop | **Fully wired** | `CognitiveLoop.process()` runs the full 7-step flow. Manas↔Buddhi oscillation (sankalpa-vikalpa) up to 3 cycles. Chitta consolidation closes the learning loop. |
| L. Sabha | Consensus | **Implemented + enhanced (opt-in)** | 5 voting agents (planner, critic, guardian, historian, curator). `DebateEngine` (counter-arguments, vote shifting). DB-persisted deliberations. Majority rule with dissent logging. `sabha_enabled=False` by default. |
| - Witness/Sakshi | Audit reflection | **Implemented** | `AtmanWitness` auto-observes every impression via the stack bus. Sliding window of 100 observations. `AtmanReport` with uncertainty, coherence, quality metrics, plus compatibility fields. |

### PRD "Highest-Priority Missing Pieces" (Section 4)

| Priority | Piece | Status |
|---|---|---|
| 1 | Attention router | Done — `AttentionRouter` + `WorkingMemory` |
| 2 | Self model | Done — `SelfModel` + `i_sense` |
| 3 | Multi-store memory | Done — 5 types + `_infer_store_type` + decay + reconsolidation |
| 4 | Evaluator/Buddhi engine | Done — confidence + contradiction + strategy + answer generation |
| 5 | Reflection + reconsolidation | Done — Witness/Sakshi auto-observe + Chitta trace-linked consolidation |
| 6 | Action-outcome learning ledger | Done — Karma structured effects → Chitta |

### Recently Implemented (this cycle)

- **Indriya connectors:** `FileWatcherConnector`, `ContextSignalConnector`, `VisionConnector` — extensible `Connector` protocol
- **Buddhi analysis:** `ChangeDetector` (context diff), `CostBenefitAnalyzer` (with Karma regret penalty), `DecisionMemoGenerator`
- **Chitta extensions:** `EmotionalTagger` (valence/arousal), `TensionTracker` (DB-persisted conflicts), `MemorySummarizer`, `ExperienceReplayBuffer`
- **Viveka extended:** `ValueAlignmentCheck`, `PrecedentCheck`, `ConsequenceModeler`, `StakeholderImpactCheck`, `DecisionPolicyCheck` — 4→9 checks
- **Sabha enhanced:** `HistorianAgent` (Karma), `CuratorAgent` (Chitta), `DebateEngine` — 3→5 agents + debate + DB persistence
- **Prana enhanced:** `EnergyEstimator`, `ReminderQueue` (DB-persisted), `BudgetBridge` (kernel integration)
- **Decision bridge:** `AntahkaranaDecisionBridge` emits `RuntimeDecisionRecord`s into governance audit trail. 5 namespace keys (`antahkarana.buddhi.judgment`, `antahkarana.viveka.gate`, etc.), 6 opt-in config flags, cross-DB correlation via `trace_id`.

### Still Roadmap / Partial

- **Indriya:** browser clipper, calendar/email readers, voice capture, location/device context connectors
- **Sabha:** full LLM-backed deliberation beyond the deterministic 5-agent baseline
- **Viveka:** reputational risk checks, long-term multi-step consequence modeling, LLM-backed policy reasoning
- **Chitta:** raw trace auditability, LLM-powered summarization (current is concatenation-based)

---

## File Structure

```
brain/antahkarana/
    __init__.py          # Public API: AntahkaranaStack, AntahkaranaDecisionBridge, Impulse, Impression, LayerID
    contracts.py         # Impulse, Impression, LayerID, LayerHandler protocol
    config.py            # AntahkaranaConfig — feature flags and tuning
    stack.py             # AntahkaranaStack — central coordination bus
    loop.py              # CognitiveLoop — Shravana-Manana-Nididhyasana
    builder.py           # build_stack() — factory assembling all layers
    decision_bridge.py   # AntahkaranaDecisionBridge — emits RuntimeDecisionRecords
    db.py                # ensure_schema() + get_connection() — 12 SQLite tables, WAL mode
    README.md            # This file

    indriya/
        adapter.py       # IndriyaAdapter — sensory normalization + connector polling
        connectors.py    # Connector protocol + FileWatcher, ContextSignal, Vision

    manas/
        salience.py      # SalienceScorer — 6-signal weighted scoring
        attention.py     # AttentionRouter — routing + focus management
        focus.py         # FocusObject — current attention target
        interrupt.py     # InterruptQueue — priority-based preemption
        working_memory.py # WorkingMemory — short-horizon context assembly

    chitta/
        models.py        # ChittaMemory dataclass
        store.py         # ChittaStore — 5-type memory with recall
        decay.py         # ForgettingCurve — Ebbinghaus decay + refresh
        importance.py    # ImportanceWeighter — deterministic scoring
        reconsolidation.py  # Reconsolidator — update on reuse
        emotional_tagger.py # EmotionalTagger — keyword valence/arousal
        tension_tracker.py  # TensionTracker — conflicting memory detection
        summarizer.py    # MemorySummarizer — compress N memories into one
        replay_buffer.py # ExperienceReplayBuffer — batch prune/strengthen
        evals.py         # ChittaEvalHarness — recall/staleness/contradiction/helpfulness

    ahamkara/
        model.py         # SelfModel, Role — identity dataclasses
        layer.py         # AhamkaraLayer — persistence + enrichment

    buddhi/
        models.py        # ConfidenceAssessment, Contradiction, BuddhiPlan
        engine.py        # BuddhiEngine — strategy selection + extended reasoning
        confidence.py    # ConfidenceCalibrator — assess context quality
        contradiction.py # ContradictionDetector — temporal + factual
        change_detector.py  # ChangeDetector — diff context snapshots
        cost_benefit.py  # CostBenefitAnalyzer — benefit vs risk scoring
        decision_memo.py # DecisionMemoGenerator — structured memos

    karma/
        models.py        # KarmaEntry dataclass
        ledger.py        # KarmaLedger — record, lessons, regrets

    sankalpa/
        models.py        # Goal dataclass
        registry.py      # GoalRegistry — CRUD + alignment scoring

    viveka/
        models.py        # VivekaCheck, VivekaVerdict
        gate.py          # VivekaGate — 9-check ethics gate (+ decision policy catalog)
        checks.py        # ValueAlignment, Precedent, Consequence, Stakeholder, YamaNiyama

    sabha/
        models.py        # AgentVote, DissentRecord, SabhaVerdict
        consensus.py     # Sabha — 5-agent deliberation + DB persistence
        agents.py        # HistorianAgent, CuratorAgent
        debate.py        # DebateEngine — counter-arguments + vote shifting

    prana/
        manager.py       # PranaManager — mode + energy + load shedding + reminders
        energy.py        # EnergyEstimator — cost-table by impulse kind
        reminders.py     # ReminderQueue — persisted deferred impulses
        budget_bridge.py # BudgetBridge — kernel RunBudget integration

    dhyana/
        session.py       # DhyanaSession + DhyanaLayer — Dharana/Dhyana focus mode

    atman/
        witness.py       # AtmanWitness + AtmanReport — Witness/Sakshi audit
```

---

## Smoke Test

```bash
# 1. Verify all layers register
sb antahkarana status
# Expected: 11 layers, all "ok"

# 2. Run a query through the loop
sb antahkarana process "What is the Antahkarana Stack?" --json
# Expected: trace_id, confidence, impression_count >= 1

# 3. Verify DB tables exist (dedicated antahkarana.db)
sqlite3 ~/.secondbrain/state/antahkarana.db ".tables" | tr ' ' '\n' | grep -E 'antahkarana|manas|chitta|ahamkara|karma|sankalpa|sabha|prana'
# Expected: 12 tables — antahkarana_impulses, antahkarana_impressions,
#   manas_salience_log, manas_focus_history, chitta_memories, chitta_tensions,
#   ahamkara_profile, ahamkara_social_graph, karma_ledger, sankalpa_goals,
#   sabha_deliberations, prana_reminders

# 4. Run tests
.venv/bin/python -m pytest tests/antahkarana/test_antahkarana.py -q
# Expected: 168 passed
```
