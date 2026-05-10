# Vedic Architecture Implementation Plan

**Reference:** [vedic-architecture-prd.md](vedic-architecture-prd.md)
**Date:** 2026-03-15
**Scope:** Refactor SecondBrain from a tool-centric system into an Antahkarana Stack — a living cognitive loop.

---

## Implementation Status Snapshot

This document remains the full roadmap, but parts of it are now implemented in
`brain/antahkarana/`.

Implemented now:
- Core Antahkarana contracts, SQLite schema, and central stack bus
- `indriya`, `manas`, `buddhi`, `chitta`, `ahamkara`, `karma`, `sankalpa`, `viveka`, `prana`, `dhyana`, and `atman` layer handlers
- A corrected `CognitiveLoop` wiring: `Prana → Indriya → Dhyana → Manas → Ahamkara/Sankalpa → Buddhi → Viveka → Karma → Chitta → Atman`
- Manas working-memory assembly that pulls from sensory input, Chitta recall, Ahamkara identity, and Sankalpa goals
- Karma residue flowing into Chitta consolidation with trace-linked impression metadata
- Versioned Antahkarana prompt specs under `brain/prompts/specs/antahkarana/`, with optional provider-backed enrichment for Manas, Buddhi, Chitta, Ahamkara, Karma, Viveka, Sabha, and Atman

Still roadmap / partial:
- richer Indriya connectors like browser clipper, file watchers, and context signals
- deeper Buddhi analysis features such as what-changed analysis and cost/benefit modeling
- richer Chitta taxonomy beyond the currently implemented five stores
- stronger Viveka, Sabha, and Prana behavior beyond the deterministic baseline

Use this plan as the target architecture; use `brain/antahkarana/README.md` as
the source of truth for behavior already present in the codebase.

---

## Current State → Target State

### What exists today (audit)

| Vedic Layer | Current Module | Coverage | Gap |
|---|---|---|---|
| **Indriya** (perception) | `brain/ingest/` — 7-stage pipeline, 13 SourceTypes, RawCapture envelope | ~70% | No real-time watchers, no browser clipper, no location/device context |
| **Manas** (attention) | `brain/context/retriever.py` — layer weights, token budgets | ~20% | No salience scoring, no novelty detection, no interrupt queue, no focus object |
| **Buddhi** (reasoning) | `brain/agent/agentic.py` + `brain/decisions/` + `brain/data_agent/` | ~40% | No contradiction detector, no what-changed analyzer, no cost/benefit engine, no confidence calibration |
| **Chitta** (memory) | `brain/kernel/memory.py` (3-tier) + `brain/memory/` (MemoryStore) | ~50% | No procedural memory, no value memory, no decay/forgetting, no reconsolidation, no emotional tags |
| **Ahamkara** (identity) | `brain/identity/` — EntityRegistry + LineageStore | ~15% | No user profile, no preferences, no role model, no social graph, no "why this matters to me" |
| **Prana** (runtime) | `brain/kernel/run_context.py` — RunBudget, ToolExecutor | ~30% | No wake/sleep, no urgency routing, no overload protection, no heartbeat |
| **Atman** (witness) | `brain/obs/` — OTEL tracing | ~15% | No meta-cognition, no uncertainty awareness, no self-monitoring of output quality |
| **Sankalpa** (intention) | `brain/tasks/` — basic task management | ~10% | No goal hierarchy, no commitment tracker, no priority arbitration |
| **Karma** (learning) | `brain/state/event_log.py` — append-only audit | ~15% | No outcome labeling, no regret markers, no reward model, no habit learning |
| **Viveka** (ethics) | `brain/policies/` + `brain/kernel/tool_policy.py` | ~35% | No source reliability scoring, no consequence evaluator, no truthfulness checks |
| **Sabha** (multi-agent) | `brain/agent/agentic.py` — planner+critic, `brain/grounded/` | ~25% | No formal consensus protocol, no dissent logging, no historian/curator roles |

### Target: Antahkarana Stack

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

Data flow: Indriya → Manas → Buddhi → Karma → (reconsolidate into Chitta)
Identity: Ahamkara colors every Buddhi decision
Guard: Viveka gates every Karma action
Loop:  Shravana (capture) → Manana (reflect) → Nididhyasana (consolidate)
```

---

## Guiding Principles

1. **Wrap, don't rewrite.** Every existing module maps to a Vedic layer. The overhaul introduces coordination contracts between layers, not replacement of working code.
2. **One new package: `brain/antahkarana/`.** Layer contracts, the attention router, the self-model, and the reconsolidation loop live here. Existing packages (`ingest/`, `memory/`, `decisions/`, etc.) get thin adapter interfaces so they plug into the stack.
3. **SQLite-native.** All new state (salience scores, self-model, karma ledger, sankalpa goals) goes into the existing SQLite DB via new tables. No new storage engines.
4. **Local-first, LLM-optional.** Every layer must have a deterministic fallback. LLM calls enhance but never gate the loop.
5. **Incremental delivery.** Each phase ships a working `sb` command and passes tests before the next phase starts.

---

## Phase 0 — Foundation: Antahkarana Contracts (Week 1-2)

**Goal:** Define the inter-layer protocol so all subsequent phases plug in cleanly.

### 0.1 Create `brain/antahkarana/` package

```
brain/antahkarana/
    __init__.py          # public API: AntahkaranaStack, LayerMessage
    contracts.py         # LayerMessage, LayerID enum, Impulse, Impression
    stack.py             # AntahkaranaStack — the central bus
    registry.py          # layer registration + discovery
```

### 0.2 Core data contracts

```python
# contracts.py
class LayerID(str, Enum):
    INDRIYA   = "indriya"    # perception
    MANAS     = "manas"      # attention
    BUDDHI    = "buddhi"     # reasoning
    CHITTA    = "chitta"     # memory
    AHAMKARA  = "ahamkara"  # identity
    PRANA     = "prana"      # runtime
    ATMAN     = "atman"      # witness
    SANKALPA  = "sankalpa"  # intention
    KARMA     = "karma"      # action-learning
    VIVEKA    = "viveka"     # ethics
    DHYANA    = "dhyana"     # focus
    SABHA     = "sabha"      # consensus

@dataclass(frozen=True)
class Impulse:
    """A signal flowing between layers (Vedic: vritti)."""
    source: LayerID
    target: LayerID
    kind: str               # "percept", "salience", "judgment", "recall", etc.
    payload: dict[str, Any]
    trace_id: str
    timestamp: datetime
    priority: float = 0.5   # 0=background, 1=urgent
    ttl_ms: int = 30_000

@dataclass
class Impression:
    """A residue left by processing (Vedic: samskara)."""
    impulse_id: str
    layer: LayerID
    outcome: str            # "accepted", "rejected", "deferred", "transformed"
    residue: dict[str, Any] # what to store in chitta
    confidence: float
```

### 0.3 AntahkaranaStack — the central bus

```python
# stack.py
class AntahkaranaStack:
    """Central coordination bus. Layers register handlers; impulses flow through."""

    def __init__(self, event_log: EventLog, settings: Settings):
        self._handlers: dict[LayerID, LayerHandler] = {}
        self._event_log = event_log
        self._settings = settings

    def register(self, layer_id: LayerID, handler: LayerHandler) -> None: ...
    def send(self, impulse: Impulse) -> Impression: ...
    def broadcast(self, impulse: Impulse) -> list[Impression]: ...
    def pipeline(self, impulses: list[Impulse]) -> list[Impression]:
        """Execute the canonical flow: Indriya→Manas→Buddhi→Karma."""
        ...
```

### 0.4 LayerHandler protocol

```python
class LayerHandler(Protocol):
    layer_id: LayerID
    def handle(self, impulse: Impulse, ctx: KernelRunContext) -> Impression: ...
    def health(self) -> dict[str, Any]: ...
```

### 0.5 DB migrations

New tables (all in existing SecondBrain SQLite):

```sql
-- impulse audit trail
CREATE TABLE IF NOT EXISTS antahkarana_impulses (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    target TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload_json TEXT,
    trace_id TEXT,
    priority REAL DEFAULT 0.5,
    created_at TEXT DEFAULT (datetime('now')),
    ttl_ms INTEGER DEFAULT 30000
);

-- impression (residue) log
CREATE TABLE IF NOT EXISTS antahkarana_impressions (
    id TEXT PRIMARY KEY,
    impulse_id TEXT REFERENCES antahkarana_impulses(id),
    layer TEXT NOT NULL,
    outcome TEXT NOT NULL,
    residue_json TEXT,
    confidence REAL,
    created_at TEXT DEFAULT (datetime('now'))
);
```

### 0.6 Tests

- `tests/test_antahkarana_contracts.py` — serialization, enum coverage, frozen constraints
- `tests/test_antahkarana_stack.py` — register, send, pipeline ordering, broadcast

### 0.7 CLI

- `sb antahkarana status` — show registered layers, health, impulse counts
- `sb antahkarana trace <trace_id>` — show impulse→impression chain for a run

**Deliverable:** The bus exists, all layers can register, impulses flow and are logged. No behavior change yet.

---

## Phase 1 — Manas: Attention Router (Week 3-4)

**Goal:** Replace static layer-weight retrieval with a dynamic attention system. This is the #1 priority from the PRD.

### 1.1 Create `brain/antahkarana/manas/`

```
brain/antahkarana/manas/
    __init__.py
    attention.py      # AttentionRouter — the core engine
    salience.py       # SalienceScorer — multi-signal scoring
    focus.py          # FocusObject — current attention target
    interrupt.py      # InterruptQueue — preemption handling
    working_memory.py # short-horizon context window
```

### 1.2 SalienceScorer

Computes a salience score for any incoming impulse using multiple signals:

```python
class SalienceScorer:
    def score(self, impulse: Impulse, self_model: SelfModel, chitta: ChittaStore) -> float:
        signals = {
            "recency":    self._recency_score(impulse),      # time decay
            "relevance":  self._relevance_score(impulse, self_model),  # ahamkara alignment
            "novelty":    self._novelty_score(impulse, chitta),  # not-seen-before bonus
            "urgency":    impulse.priority,                   # explicit priority
            "open_loop":  self._open_loop_score(impulse),     # unresolved tension bonus
            "goal_align": self._goal_alignment(impulse),      # sankalpa registry match
        }
        return self._weighted_combine(signals)
```

**Scoring weights** stored in `settings.antahkarana.manas.salience_weights` (configurable).

**Novelty detection:** Hash impulse payload, check against a bloom filter of recent impressions in chitta. High novelty = score boost.

### 1.3 AttentionRouter

```python
class AttentionRouter(LayerHandler):
    layer_id = LayerID.MANAS

    def handle(self, impulse: Impulse, ctx: KernelRunContext) -> Impression:
        score = self.scorer.score(impulse, self.self_model, self.chitta)
        if score < self.threshold:
            return Impression(outcome="deferred", residue={"score": score})

        # Update focus
        self.focus.update(impulse, score)

        # Assemble working context window
        context = self.working_memory.assemble(
            focus=self.focus.current,
            budget_tokens=ctx.budget.max_prompt_tokens,
            chitta=self.chitta,
            ahamkara=self.self_model,
        )

        # Forward enriched impulse to buddhi
        enriched = Impulse(
            source=LayerID.MANAS,
            target=LayerID.BUDDHI,
            kind="attended",
            payload={**impulse.payload, "context": context, "salience": score},
            trace_id=impulse.trace_id,
            priority=score,
        )
        return Impression(outcome="accepted", residue={"forwarded_to": "buddhi", "score": score})
```

### 1.4 FocusObject

```python
@dataclass
class FocusObject:
    """What the system is currently attending to."""
    current: Impulse | None = None
    score: float = 0.0
    since: datetime | None = None
    competing: list[tuple[Impulse, float]] = field(default_factory=list)  # sankalpa-vikalpa

    def update(self, impulse: Impulse, score: float) -> None:
        if score > self.score:
            if self.current:
                self.competing.append((self.current, self.score))
            self.current = impulse
            self.score = score
            self.since = datetime.utcnow()
```

### 1.5 InterruptQueue

For real-time inputs (voice, calendar alerts, email) that need to preempt current focus:

```python
class InterruptQueue:
    def __init__(self, preemption_threshold: float = 0.85):
        self._queue: list[tuple[float, Impulse]] = []  # min-heap by -priority

    def push(self, impulse: Impulse, salience: float) -> bool:
        """Returns True if this interrupt should preempt current focus."""
        heapq.heappush(self._queue, (-salience, impulse))
        return salience >= self.preemption_threshold

    def pop(self) -> Impulse | None: ...
```

### 1.6 Wire into existing ContextRetriever

The existing `brain/context/retriever.py` becomes the **Manas working memory assembler**:

```python
# brain/context/retriever.py — add adapter method
class ContextRetriever:
    def assemble_for_manas(
        self, focus: Impulse, salience: float, self_model: SelfModel | None = None
    ) -> ContextPyramidResult:
        """Manas-aware context assembly: boost layers aligned with focus + identity."""
        weights = self._default_weights.copy()
        if self_model:
            # Ahamkara influence: boost layers matching user's current themes
            for layer, boost in self_model.layer_boosts().items():
                weights[layer] = weights.get(layer, 1.0) * boost
        # Recency boost
        weights[ContextLayer.USAGE] *= (1.0 + salience)
        return self.retrieve(focus.payload.get("query", ""), layer_weights=weights)
```

### 1.7 DB additions

```sql
CREATE TABLE IF NOT EXISTS manas_salience_log (
    id TEXT PRIMARY KEY,
    impulse_id TEXT,
    scores_json TEXT,       -- {"recency": 0.8, "novelty": 0.6, ...}
    final_score REAL,
    outcome TEXT,           -- "attended", "deferred", "interrupted"
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS manas_focus_history (
    id TEXT PRIMARY KEY,
    impulse_id TEXT,
    score REAL,
    started_at TEXT,
    ended_at TEXT,
    displaced_by TEXT       -- impulse_id that took over
);
```

### 1.8 Tests

- `tests/test_manas_salience.py` — scoring signals, weight config, edge cases
- `tests/test_manas_attention.py` — routing, focus switching, interrupt preemption
- `tests/test_manas_integration.py` — end-to-end: ingest → manas → buddhi forwarding

### 1.9 CLI

- `sb manas focus` — show current focus object and competing thoughts
- `sb manas salience <text>` — compute salience score for a query (debug tool)

**Deliverable:** Every `sb ask` and `sb ingest` flows through Manas. Salience scores are logged. Context retrieval is dynamically weighted by attention + identity.

---

## Phase 2 — Chitta: Multi-Store Memory (Week 5-7)

**Goal:** Upgrade the 3-tier memory into a 7-store Chitta with decay, reconsolidation, and emotional tagging.

### 2.1 Create `brain/antahkarana/chitta/`

```
brain/antahkarana/chitta/
    __init__.py
    store.py            # ChittaStore — unified facade
    episodic.py         # EpisodicStore — events with temporal context
    semantic.py         # SemanticStore — concepts, frameworks, definitions
    procedural.py       # ProceduralStore — how-to patterns, workflows
    preference.py       # PreferenceStore — likes, dislikes, defaults
    value.py            # ValueStore — principles, non-negotiables
    decay.py            # ForgettingCurve — time-based decay + access refresh
    reconsolidation.py  # Reconsolidator — update memories on re-access
    emotional.py        # ImportanceWeighter — emotional/importance tags
```

### 2.2 Memory taxonomy (new tables)

```sql
-- Extends existing memory table with Chitta metadata
CREATE TABLE IF NOT EXISTS chitta_memories (
    id TEXT PRIMARY KEY,
    store_type TEXT NOT NULL,  -- "episodic","semantic","procedural","preference","value"
    content TEXT NOT NULL,
    metadata_json TEXT,
    importance REAL DEFAULT 0.5,    -- emotional/importance weight
    decay_rate REAL DEFAULT 0.01,   -- per-day decay
    last_accessed TEXT,
    access_count INTEGER DEFAULT 0,
    strength REAL DEFAULT 1.0,      -- current memory strength (decays over time)
    source_impulse_id TEXT,         -- which impulse created this
    consolidated_from TEXT,         -- if reconsolidated, what it replaced
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE INDEX idx_chitta_store_type ON chitta_memories(store_type);
CREATE INDEX idx_chitta_strength ON chitta_memories(strength);
```

### 2.3 ForgettingCurve

```python
class ForgettingCurve:
    """Ebbinghaus-inspired decay with access-refresh."""

    def current_strength(self, memory: ChittaMemory) -> float:
        days_since = (now() - memory.last_accessed).days
        base_decay = memory.strength * math.exp(-memory.decay_rate * days_since)
        importance_floor = memory.importance * 0.3  # important things never fully decay
        return max(base_decay, importance_floor)

    def on_access(self, memory: ChittaMemory) -> ChittaMemory:
        """Strengthen on retrieval (spaced repetition effect)."""
        memory.access_count += 1
        memory.strength = min(1.0, memory.strength + 0.1)
        memory.last_accessed = now()
        memory.decay_rate *= 0.9  # slower decay after repeated access
        return memory
```

### 2.4 Reconsolidator

Every time a memory is retrieved and used, it may be updated:

```python
class Reconsolidator:
    """Memories are not static — they are updated by reuse (Vedic: samskaras evolve)."""

    def reconsolidate(
        self, memory: ChittaMemory, new_context: dict, llm: LLMProvider | None
    ) -> ChittaMemory:
        if llm and self._significant_new_info(memory, new_context):
            # LLM merges old memory + new context into updated memory
            updated = self._llm_merge(memory, new_context, llm)
            updated.consolidated_from = memory.id
            return updated
        # Deterministic fallback: just refresh strength
        return self.forgetting.on_access(memory)
```

### 2.5 Emotional/Importance tagging

```python
class ImportanceWeighter:
    """Tags memories with importance based on multiple signals."""

    def compute_importance(self, content: str, context: dict) -> float:
        signals = [
            self._decision_involvement(context),   # was this part of a decision?
            self._person_involvement(context),      # involves important people?
            self._goal_alignment(context),          # aligns with sankalpa goals?
            self._emotional_markers(content),       # surprise, urgency, risk words
            self._repetition_frequency(content),    # mentioned often?
        ]
        return self._combine(signals)
```

### 2.6 Wire existing memory into Chitta

The existing `brain/kernel/memory.py` MemoryBundle maps:

| Existing | Chitta Store | Migration |
|---|---|---|
| `WorkingMemory` | Manas working context (Phase 1) | Stays in-process, referenced by Manas |
| `EpisodicMemory` | `chitta.episodic` | Thin adapter: existing EventLog writes → chitta_memories with store_type="episodic" |
| `DurableMemory` | `chitta.semantic` + `chitta.preference` | Split by category: facts → semantic, preferences → preference |
| `MemoryStore` | ChittaStore facade | Adapter: `MemoryStore.search()` delegates to `ChittaStore.recall()` |

**No breaking changes.** MemoryBundle continues to work; ChittaStore wraps it with richer taxonomy.

### 2.7 ChittaStore facade

```python
class ChittaStore(LayerHandler):
    layer_id = LayerID.CHITTA

    def __init__(self, db_path: str, memory_bundle: MemoryBundle):
        self.episodic = EpisodicStore(db_path)
        self.semantic = SemanticStore(db_path)
        self.procedural = ProceduralStore(db_path)
        self.preference = PreferenceStore(db_path)
        self.value = ValueStore(db_path)
        self.forgetting = ForgettingCurve()
        self.reconsolidator = Reconsolidator(self.forgetting)
        self._bundle = memory_bundle  # backward compat

    def store(self, impression: Impression) -> str:
        """Route an impression to the correct sub-store based on content analysis."""
        store_type = self._classify_store_type(impression)
        importance = self.importance_weighter.compute_importance(...)
        return self._stores[store_type].put(impression, importance)

    def recall(self, query: str, *, store_types: list[str] | None = None,
               min_strength: float = 0.1, top_k: int = 10) -> list[ChittaMemory]:
        """Cross-store retrieval with strength filtering and reconsolidation."""
        results = []
        for store in self._active_stores(store_types):
            results.extend(store.search(query, top_k=top_k))
        # Filter by strength (forgetting curve)
        results = [r for r in results if self.forgetting.current_strength(r) >= min_strength]
        # Reconsolidate accessed memories
        for r in results:
            self.reconsolidator.reconsolidate(r, {"query": query}, llm=None)
        return sorted(results, key=lambda r: r.strength * r.importance, reverse=True)[:top_k]
```

### 2.8 Tests

- `tests/test_chitta_stores.py` — each sub-store CRUD
- `tests/test_chitta_decay.py` — forgetting curve math, access refresh, importance floor
- `tests/test_chitta_reconsolidation.py` — merge scenarios, deterministic fallback
- `tests/test_chitta_integration.py` — end-to-end: impression → store → recall with decay

### 2.9 CLI

- `sb chitta stats` — memory counts by store type, avg strength, decay stats
- `sb chitta recall <query>` — cross-store retrieval with strength display
- `sb chitta decay-report` — list memories approaching forgetting threshold

**Deliverable:** Memory is no longer flat. Seven stores with decay, reconsolidation, and importance. Existing MemoryBundle unchanged.

---

## Phase 3 — Ahamkara: Self Model (Week 8-9)

**Goal:** Build the "I-maker" — the system that knows who the user is, what they care about, and how they decide.

### 3.1 Create `brain/antahkarana/ahamkara/`

```
brain/antahkarana/ahamkara/
    __init__.py
    self_model.py     # SelfModel — the core identity object
    preferences.py    # PreferenceEngine — taste, style, defaults
    roles.py          # RoleManager — hats the user wears
    social.py         # SocialGraph — relationships and strength
    patterns.py       # DecisionPatterns — "how I usually decide"
```

### 3.2 SelfModel

```python
@dataclass
class SelfModel:
    """The I-maker. Colors every Buddhi decision with identity."""
    user_id: str
    name: str
    roles: list[Role]                    # "founder", "father", "engineer", ...
    current_themes: list[str]            # "scaling the product", "health focus", ...
    long_term_ambitions: list[str]
    values: list[str]                    # "transparency", "family first", ...
    constraints: list[str]              # "no meetings before 9am", ...
    taste_profile: dict[str, float]     # {"concise_writing": 0.9, "visual": 0.7, ...}
    project_ownership: dict[str, str]   # project → role ("owner", "advisor", "contributor")
    decision_patterns: list[DecisionPattern]  # learned from karma layer

    def layer_boosts(self) -> dict[str, float]:
        """Manas uses this to bias context retrieval toward what matters to user."""
        boosts = {}
        for theme in self.current_themes:
            # Boost layers relevant to active themes
            ...
        return boosts

    def relevance_to_me(self, content: str) -> float:
        """How relevant is this content to my identity, goals, and current themes?"""
        ...
```

### 3.3 Persistence

```sql
CREATE TABLE IF NOT EXISTS ahamkara_profile (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    field TEXT NOT NULL,       -- "role", "theme", "ambition", "value", "constraint", "taste", "pattern"
    content TEXT NOT NULL,
    confidence REAL DEFAULT 0.5,
    source TEXT,               -- how we learned this ("explicit", "inferred", "karma_learned")
    active BOOLEAN DEFAULT 1,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS ahamkara_social_graph (
    id TEXT PRIMARY KEY,
    person TEXT NOT NULL,
    relationship TEXT,         -- "colleague", "friend", "report", "manager"
    strength REAL DEFAULT 0.5,
    last_interaction TEXT,
    context TEXT               -- "project X", "weekly 1:1"
);
```

### 3.4 Bootstrap: Learn from existing data

```python
class SelfModelBootstrapper:
    """Build initial self-model from existing vault, memories, and event log."""

    def bootstrap(self, vault_path: str, memory_store: MemoryStore,
                  event_log: EventLog) -> SelfModel:
        # 1. Scan vault for recurring topics, people, projects
        # 2. Scan event log for decision patterns
        # 3. Scan memories for stated preferences and values
        # 4. Ask user to confirm/correct (interactive CLI session)
        ...
```

### 3.5 Ahamkara in the pipeline

Every Buddhi decision is colored by Ahamkara:

```python
# In Buddhi's handle():
def handle(self, impulse: Impulse, ctx: KernelRunContext) -> Impression:
    self_model = self.stack.get_handler(LayerID.AHAMKARA).self_model
    # "This matters to the user because..." reasoning
    relevance = self_model.relevance_to_me(impulse.payload.get("query", ""))
    # Boost/demote based on identity alignment
    impulse.payload["identity_context"] = {
        "relevance": relevance,
        "active_roles": [r.name for r in self_model.roles if r.active],
        "current_themes": self_model.current_themes,
    }
```

### 3.6 Tests

- `tests/test_ahamkara_model.py` — SelfModel CRUD, relevance scoring, layer boosts
- `tests/test_ahamkara_social.py` — social graph operations
- `tests/test_ahamkara_bootstrap.py` — bootstrap from vault/memory/events

### 3.7 CLI

- `sb ahamkara show` — display current self-model
- `sb ahamkara set-role <role>` / `sb ahamkara set-theme <theme>` — explicit updates
- `sb ahamkara bootstrap` — run interactive self-model bootstrapping
- `sb ahamkara why <query>` — explain "why does this matter to me?"

**Deliverable:** The system knows who the user is. Every retrieval and decision is colored by identity.

---

## Phase 4 — Buddhi: Reasoning Engine (Week 10-12)

**Goal:** Separate reasoning from retrieval. Buddhi receives attended+identity-enriched impulses from Manas and makes determinations.

### 4.1 Create `brain/antahkarana/buddhi/`

```
brain/antahkarana/buddhi/
    __init__.py
    engine.py              # BuddhiEngine — the core discriminator
    planner.py             # ActionPlanner — what to do next
    evaluator.py           # Evaluator — judge quality/truth of information
    contradiction.py       # ContradictionDetector — find conflicts in knowledge
    confidence.py          # ConfidenceCalibrator — how sure are we?
    what_changed.py        # ChangeAnalyzer — what's different since last time?
    cost_benefit.py        # TradeoffEngine — weigh options
```

### 4.2 BuddhiEngine

```python
class BuddhiEngine(LayerHandler):
    layer_id = LayerID.BUDDHI

    def handle(self, impulse: Impulse, ctx: KernelRunContext) -> Impression:
        """Nishchaya — determination. Receives attended impulse, produces judgment."""

        kind = impulse.kind
        if kind == "attended":
            return self._reason_about_query(impulse, ctx)
        elif kind == "action_proposal":
            return self._evaluate_action(impulse, ctx)
        elif kind == "contradiction_check":
            return self._check_contradictions(impulse, ctx)
        ...

    def _reason_about_query(self, impulse: Impulse, ctx: KernelRunContext) -> Impression:
        context = impulse.payload["context"]
        identity = impulse.payload.get("identity_context", {})

        # 1. Evaluate confidence in available context
        confidence = self.confidence_calibrator.assess(context)

        # 2. Check for contradictions in retrieved context
        contradictions = self.contradiction_detector.find(context)

        # 3. Plan response strategy
        plan = self.planner.plan(
            query=impulse.payload["query"],
            context=context,
            confidence=confidence,
            contradictions=contradictions,
            identity=identity,
        )

        # 4. If confidence too low → request more retrieval (back to Manas)
        if confidence.score < self.confidence_threshold:
            return Impression(
                outcome="deferred",
                residue={"reason": "low_confidence", "needs": confidence.gaps}
            )

        # 5. Forward plan to execution (Karma layer)
        return Impression(
            outcome="accepted",
            residue={"plan": plan, "confidence": confidence.score}
        )
```

### 4.3 ContradictionDetector

```python
class ContradictionDetector:
    """Finds conflicts between retrieved context items, memories, and prior decisions."""

    def find(self, context: list[ContextItem]) -> list[Contradiction]:
        contradictions = []
        # Pairwise comparison (deterministic: date conflicts, numeric conflicts)
        for a, b in combinations(context, 2):
            if self._temporal_conflict(a, b):
                contradictions.append(Contradiction("temporal", a, b))
            if self._factual_conflict(a, b):
                contradictions.append(Contradiction("factual", a, b))
        # LLM-enhanced (optional): semantic contradiction detection
        if self.llm and len(context) <= 20:
            contradictions.extend(self._llm_contradiction_check(context))
        return contradictions
```

### 4.4 ConfidenceCalibrator

```python
class ConfidenceCalibrator:
    """Assesses how confident the system should be in its context/answer."""

    def assess(self, context: list[ContextItem]) -> ConfidenceAssessment:
        return ConfidenceAssessment(
            score=self._aggregate_score(context),
            source_diversity=self._count_unique_sources(context),
            temporal_spread=self._temporal_spread(context),
            gaps=self._identify_gaps(context),     # what's missing?
            staleness=self._avg_age(context),       # how old is this info?
        )
```

### 4.5 Wire existing modules into Buddhi

| Existing | Buddhi Role | Integration |
|---|---|---|
| `brain/decisions/DecisionResolver` | Policy lookup for Buddhi judgments | Buddhi calls `resolver.resolve()` for domain-specific decision specs |
| `brain/agent/agentic.py` Planner | BuddhiEngine.planner | Adapter: AgenticRuntime's planning step → `buddhi.planner.plan()` |
| `brain/agent/agentic.py` Critic | BuddhiEngine.evaluator | Adapter: Constitutional critic → `buddhi.evaluator.evaluate()` |
| `brain/data_agent/` ClassifiedIntent | BuddhiEngine routing | Intent classification feeds Buddhi's strategy selection |

### 4.6 Tests

- `tests/test_buddhi_engine.py` — routing, plan generation, confidence gating
- `tests/test_buddhi_contradiction.py` — temporal, factual, semantic conflicts
- `tests/test_buddhi_confidence.py` — calibration, gap identification
- `tests/test_buddhi_integration.py` — manas→buddhi→karma flow

### 4.7 CLI

- `sb buddhi evaluate <query>` — show confidence, contradictions, plan for a question
- `sb buddhi contradictions` — scan chitta for known contradictions

**Deliverable:** Reasoning is separated from retrieval. Buddhi gates low-confidence answers, detects contradictions, and plans before acting.

---

## Phase 5 — Karma & Sankalpa: Action-Learning + Intention (Week 13-15)

**Goal:** Every action leaves structured residue. Goals drive priority.

### 5.1 Create `brain/antahkarana/karma/`

```
brain/antahkarana/karma/
    __init__.py
    ledger.py          # KarmaLedger — action + outcome log
    reward.py          # RewardModel — what worked, what didn't
    habit.py           # HabitTracker — recurring patterns
    regret.py          # RegretMarker — "don't repeat this"
    postmortem.py      # PostmortemStore — structured failure analysis
```

### 5.2 KarmaLedger

```python
@dataclass
class KarmaEntry:
    action_id: str
    action_type: str         # "query", "decision", "ingestion", "tool_call"
    input_summary: str
    output_summary: str
    outcome: str             # "success", "failure", "partial", "unknown"
    confidence: float
    user_feedback: str | None  # explicit thumbs up/down, correction
    regret: bool             # flagged as "don't repeat"
    lesson: str | None       # extracted learning
    created_at: datetime

class KarmaLedger(LayerHandler):
    layer_id = LayerID.KARMA

    def record(self, action: KarmaEntry) -> None:
        """Insert into DB and forward impression to Chitta for consolidation."""
        self._db_insert(action)
        if action.lesson:
            # Send lesson to Chitta as a new impression
            self.stack.send(Impulse(
                source=LayerID.KARMA,
                target=LayerID.CHITTA,
                kind="lesson_learned",
                payload={"lesson": action.lesson, "from_action": action.action_id},
            ))
```

### 5.3 Sankalpa: Goal Registry

```
brain/antahkarana/sankalpa/
    __init__.py
    goals.py           # GoalRegistry — hierarchical goals
    commitments.py     # CommitmentTracker — promises, deadlines
    priority.py        # PriorityArbiter — when goals conflict
    habits.py          # HabitEngine — streaks, cadences
```

```python
@dataclass
class Goal:
    id: str
    title: str
    parent_id: str | None     # mission → goal → subgoal hierarchy
    status: str               # "active", "paused", "completed", "abandoned"
    priority: float
    deadline: datetime | None
    success_criteria: list[str]
    progress: float           # 0.0 → 1.0
    related_projects: list[str]

class GoalRegistry:
    def active_goals(self) -> list[Goal]: ...
    def goal_alignment(self, content: str) -> float:
        """How well does this content serve active goals? Used by Manas salience."""
        ...
```

### 5.4 DB additions

```sql
CREATE TABLE IF NOT EXISTS karma_ledger (
    id TEXT PRIMARY KEY,
    action_type TEXT NOT NULL,
    input_summary TEXT,
    output_summary TEXT,
    outcome TEXT DEFAULT 'unknown',
    confidence REAL,
    user_feedback TEXT,
    regret BOOLEAN DEFAULT 0,
    lesson TEXT,
    trace_id TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS sankalpa_goals (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    parent_id TEXT,
    status TEXT DEFAULT 'active',
    priority REAL DEFAULT 0.5,
    deadline TEXT,
    success_criteria_json TEXT,
    progress REAL DEFAULT 0.0,
    related_projects_json TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);
```

### 5.5 Feedback loop: Karma → Chitta → Buddhi

```
User asks question → Buddhi plans → Karma executes → User gives feedback
    → KarmaLedger records outcome
    → If lesson learned: Impulse to Chitta (store as procedural/preference memory)
    → Next similar query: Chitta recalls lesson → Buddhi adjusts plan
```

This is the **Shravana-Manana-Nididhyasana loop** in code.

### 5.6 Tests

- `tests/test_karma_ledger.py` — record, query, feedback, regret marking
- `tests/test_sankalpa_goals.py` — CRUD, hierarchy, alignment scoring
- `tests/test_karma_chitta_loop.py` — lesson → chitta → recall cycle

### 5.7 CLI

- `sb karma log` — show recent action outcomes
- `sb karma lessons` — show extracted learnings
- `sb karma regrets` — show "don't repeat" markers
- `sb sankalpa goals` — list active goals
- `sb sankalpa add <goal>` — add a new goal
- `sb sankalpa progress <goal_id> <pct>` — update progress

**Deliverable:** Actions leave structured residue. Goals drive attention. Lessons learned feed back into memory.

---

## Phase 6 — Viveka & Sabha: Ethics + Multi-Agent (Week 16-18)

### 6.1 Viveka: Ethics Gate

Create `brain/antahkarana/viveka/`:

```python
class VivekaGate(LayerHandler):
    """'Should I?' before 'Can I?'"""
    layer_id = LayerID.VIVEKA

    def evaluate(self, action_plan: dict, ctx: KernelRunContext) -> VivekaVerdict:
        checks = [
            self._policy_check(action_plan),         # existing ToolPolicy
            self._source_reliability(action_plan),    # NEW: score source trustworthiness
            self._consequence_check(action_plan),     # NEW: long-term impact estimate
            self._consent_check(action_plan),         # NEW: does user consent to this?
            self._truthfulness_check(action_plan),    # NEW: is output verifiable?
        ]
        return VivekaVerdict(
            approved=all(c.passed for c in checks),
            concerns=[c for c in checks if not c.passed],
        )
```

Wire into existing `brain/policies/` — Viveka wraps ToolPolicy with higher-order ethical reasoning.

### 6.2 Sabha: Multi-Agent Consensus

Create `brain/antahkarana/sabha/`:

```python
class Sabha(LayerHandler):
    """Society of mind — agents deliberate, not monologue."""
    layer_id = LayerID.SABHA

    AGENT_ROLES = {
        "planner":    "proposes action plans",
        "critic":     "finds flaws and risks",
        "historian":  "recalls relevant precedents from karma/chitta",
        "curator":    "selects and ranks relevant memories",
        "guardian":   "applies viveka/ethics checks",
        "executor":   "carries out the approved plan",
    }

    def deliberate(self, proposal: dict, ctx: KernelRunContext) -> SabhaVerdict:
        votes = {}
        dissents = []
        for role, agent in self.agents.items():
            verdict = agent.evaluate(proposal, ctx)
            votes[role] = verdict
            if not verdict.approve:
                dissents.append(DissentRecord(role, verdict.reason))

        consensus = self._compute_consensus(votes)
        # Log dissent (Rigveda 10.191: align, but record disagreement)
        for d in dissents:
            self._log_dissent(d)
        return SabhaVerdict(approved=consensus, dissents=dissents)
```

### 6.3 Tests

- `tests/test_viveka_gate.py` — all check types, approval/denial
- `tests/test_sabha_consensus.py` — deliberation, dissent logging, consensus rules

### 6.4 CLI

- `sb viveka check <action>` — run ethics check on proposed action
- `sb sabha deliberate <proposal>` — run multi-agent consensus

---

## Phase 7 — Prana, Dhyana & Atman: Runtime + Focus + Witness (Week 19-21)

### 7.1 Prana: Cognitive Runtime Manager

Create `brain/antahkarana/prana/`:

```python
class PranaManager(LayerHandler):
    layer_id = LayerID.PRANA

    def __init__(self):
        self.mode: str = "active"  # "active", "passive", "sleep", "dhyana"
        self.heartbeat_interval_s: int = 60
        self.overload_threshold: int = 50  # pending impulses

    def energy_check(self, ctx: KernelRunContext) -> bool:
        """Is there budget/energy to process this?"""
        if ctx.budget.budget_exceeded():
            return False
        if self._pending_count() > self.overload_threshold:
            self._shed_load()  # drop low-priority impulses
            return False
        return True

    def schedule(self, impulse: Impulse) -> datetime:
        """When should this impulse be processed? Now, later, or on next wake."""
        if self.mode == "sleep":
            return self._next_wake_time()
        if self.mode == "dhyana" and impulse.priority < 0.9:
            return self._after_dhyana_session()
        return datetime.utcnow()
```

### 7.2 Dhyana: Focus Mode

```python
class DhyanaSession:
    """Deep work mode: single-thread, bounded context, no interrupts."""

    def __init__(self, topic: str, duration_minutes: int, ctx: KernelRunContext):
        self.topic = topic
        self.duration = duration_minutes
        self.context_lock: list[str] = []  # locked context items
        self.interrupt_buffer: list[Impulse] = []  # held until session ends

    def enter(self) -> None:
        """Lock context, suppress interrupts, set Prana to dhyana mode."""
        ...

    def exit(self) -> list[Impulse]:
        """Release buffered interrupts, unlock context, return to active mode."""
        return self.interrupt_buffer
```

### 7.3 Atman: Witness/Meta-Cognition Layer

```python
class AtmanWitness(LayerHandler):
    """The observer. Monitors all layers, detects uncertainty, reflects on quality."""
    layer_id = LayerID.ATMAN

    def observe(self, impressions: list[Impression]) -> AtmanReport:
        return AtmanReport(
            uncertainty=self._measure_uncertainty(impressions),
            coherence=self._check_coherence(impressions),
            quality=self._assess_output_quality(impressions),
            recommendations=self._meta_recommendations(impressions),
        )

    def _measure_uncertainty(self, impressions: list[Impression]) -> float:
        """How uncertain is the system about its recent outputs?"""
        confidences = [i.confidence for i in impressions if i.confidence is not None]
        if not confidences:
            return 1.0  # total uncertainty
        return 1.0 - (sum(confidences) / len(confidences))
```

### 7.4 CLI

- `sb prana status` — mode, energy, pending queue, heartbeat
- `sb dhyana start <topic> --duration 30` — enter deep work mode
- `sb dhyana end` — exit and release buffered interrupts
- `sb atman report` — meta-cognition: uncertainty, coherence, quality

---

## Phase 8 — The Living Loop: Shravana-Manana-Nididhyasana (Week 22-24)

**Goal:** Wire everything into the canonical cognitive loop so every input becomes wisdom.

### 8.1 The Loop

```python
class CognitiveLoop:
    """
    Shravana  → capture (Indriya)
    Manana    → reflect (Manas → Buddhi, with Ahamkara + Chitta)
    Nididhyasana → consolidate (Karma → Chitta reconsolidation → behavior update)
    """

    def __init__(self, stack: AntahkaranaStack):
        self.stack = stack

    def process(self, raw_input: RawCapture) -> CognitiveResult:
        ctx = KernelRunContext.create(agent_name="antahkarana")

        # 1. SHRAVANA — Perception
        percept = self.stack.send(Impulse(
            source=LayerID.INDRIYA, target=LayerID.MANAS,
            kind="percept", payload=raw_input.to_dict(), trace_id=ctx.trace_id,
        ))

        # 2. MANANA — Attention + Reasoning (may loop between Manas↔Buddhi)
        attended = self.stack.send(Impulse(
            source=LayerID.MANAS, target=LayerID.BUDDHI,
            kind="attended", payload=percept.residue, trace_id=ctx.trace_id,
        ))

        # Buddhi may defer back to Manas for more context (sankalpa-vikalpa oscillation)
        max_oscillations = 3
        for _ in range(max_oscillations):
            if attended.outcome != "deferred":
                break
            # Re-attend with narrower focus
            attended = self.stack.send(Impulse(
                source=LayerID.BUDDHI, target=LayerID.MANAS,
                kind="refine_attention", payload=attended.residue, trace_id=ctx.trace_id,
            ))
            attended = self.stack.send(Impulse(
                source=LayerID.MANAS, target=LayerID.BUDDHI,
                kind="attended", payload=attended.residue, trace_id=ctx.trace_id,
            ))

        # 3. VIVEKA gate — should we act?
        ethics_check = self.stack.send(Impulse(
            source=LayerID.BUDDHI, target=LayerID.VIVEKA,
            kind="action_proposal", payload=attended.residue, trace_id=ctx.trace_id,
        ))

        if ethics_check.outcome != "accepted":
            return CognitiveResult(blocked=True, reason=ethics_check.residue)

        # 4. KARMA — Execute + record outcome
        action_result = self.stack.send(Impulse(
            source=LayerID.BUDDHI, target=LayerID.KARMA,
            kind="execute", payload=attended.residue, trace_id=ctx.trace_id,
        ))

        # 5. NIDIDHYASANA — Consolidate into Chitta
        self.stack.send(Impulse(
            source=LayerID.KARMA, target=LayerID.CHITTA,
            kind="consolidate", payload=action_result.residue, trace_id=ctx.trace_id,
        ))

        # 6. ATMAN — Witness reflection
        self.stack.send(Impulse(
            source=LayerID.ATMAN, target=LayerID.ATMAN,
            kind="reflect", payload={"trace_id": ctx.trace_id}, trace_id=ctx.trace_id,
        ))

        return CognitiveResult(
            answer=action_result.residue.get("answer"),
            confidence=attended.residue.get("confidence"),
            plan=attended.residue.get("plan"),
            karma_id=action_result.residue.get("action_id"),
        )
```

### 8.2 Upgrade `sb ask` to use the loop

```python
# brain/cli/ask.py — upgrade
def ask(question: str, ...):
    stack = build_antahkarana_stack(settings, event_log, db_path)
    loop = CognitiveLoop(stack)
    capture = RawCapture(source_type=SourceType.CLI_TEXT, raw_text=question)
    result = loop.process(capture)
    # Display with confidence, contradictions, identity context
    ...
```

### 8.3 Upgrade `sb ingest` to use the loop

```python
# brain/cli/ingest.py — upgrade
def ingest(path: str, ...):
    stack = build_antahkarana_stack(settings, event_log, db_path)
    # Shravana: existing pipeline
    capture = existing_pipeline.process(path)
    # Manana: reflect on what was captured
    stack.send(Impulse(source=LayerID.INDRIYA, target=LayerID.MANAS,
                       kind="new_ingestion", payload=capture.to_dict(), ...))
    # Nididhyasana: consolidate into chitta
    ...
```

### 8.4 Tests

- `tests/test_cognitive_loop.py` — full loop: percept → attend → reason → act → consolidate
- `tests/test_oscillation.py` — Manas↔Buddhi deferral cycles
- `tests/test_loop_integration.py` — `sb ask` through the full Antahkarana Stack

---

## Phase 9 — Indriya Expansion: New Perception Sources (Week 25-27)

**Goal:** Add real-time sensory inputs beyond files.

### 9.1 New connectors

| Connector | Module | Integration |
|---|---|---|
| File watcher | `brain/antahkarana/indriya/file_watcher.py` | `watchdog` library, monitors vault/ and configured dirs |
| Calendar reader | `brain/antahkarana/indriya/calendar.py` | Apple Calendar via `brain/apple/` existing integration |
| Email reader | `brain/antahkarana/indriya/email.py` | Apple Mail via `brain/apple/` existing integration |
| Browser clipper | `brain/antahkarana/indriya/web_clip.py` | MCP server or local HTTP endpoint for browser extensions |
| Voice memo | `brain/antahkarana/indriya/voice.py` | Whisper/local ASR → text → ingest pipeline |
| Screenshot/image | `brain/antahkarana/indriya/vision.py` | Existing `brain/kernel/tools/vision.py` + OCR |
| Location/time | `brain/antahkarana/indriya/context_signals.py` | CoreLocation (macOS), timezone, device name |

### 9.2 Unified IndriyaAdapter

```python
class IndriyaAdapter(LayerHandler):
    layer_id = LayerID.INDRIYA

    def __init__(self, connectors: list[Connector]):
        self.connectors = connectors

    def handle(self, impulse: Impulse, ctx: KernelRunContext) -> Impression:
        """Normalize any raw input into a standard percept and forward to Manas."""
        raw = impulse.payload
        normalized = self._normalize(raw)
        return Impression(
            outcome="perceived",
            residue={"normalized": normalized, "source": raw.get("source_type")},
        )
```

Each connector implements a `Connector` protocol: `poll() -> list[RawCapture]` and optionally `watch(callback)` for real-time streams.

### 9.3 CLI

- `sb indriya sources` — list active perception sources
- `sb indriya watch --source files,calendar` — start real-time watchers

---

## Migration Strategy

### Backward compatibility

Every phase preserves existing APIs:

| Existing API | Preserved? | How |
|---|---|---|
| `sb ask <question>` | Yes | Upgraded to route through CognitiveLoop internally |
| `sb ingest <path>` | Yes | Existing pipeline runs as Indriya layer |
| `MemoryBundle.working/episodic/durable` | Yes | ChittaStore wraps MemoryBundle |
| `ContextRetriever.retrieve()` | Yes | `assemble_for_manas()` added alongside, original untouched |
| `AgenticRuntime.run()` | Yes | Buddhi adapters call into existing runtime |
| `ToolPolicy.evaluate()` | Yes | Viveka wraps existing policy engine |
| `EventLog.log()` | Yes | Karma ledger writes additionally, EventLog unchanged |

### Database migration

All new tables use `CREATE TABLE IF NOT EXISTS` — no destructive migrations. New tables coexist with existing schema.

### Feature flags

```python
# brain/antahkarana/config.py
@dataclass
class AntahkaranaConfig:
    enabled: bool = False            # master switch
    manas_enabled: bool = True       # attention router
    chitta_enhanced: bool = True     # 7-store memory
    ahamkara_enabled: bool = True    # self model
    buddhi_enhanced: bool = True     # reasoning engine
    karma_enabled: bool = True       # action learning
    viveka_enabled: bool = True      # ethics gate
    sabha_enabled: bool = False      # multi-agent (opt-in)
    dhyana_enabled: bool = True      # focus mode
    cognitive_loop: bool = True      # full Shravana-Manana-Nididhyasana
```

When `antahkarana.enabled = False`, all commands behave exactly as today.

---

## Phase Summary

| Phase | Vedic Layer | Weeks | New Files | New Tests | Key Deliverable |
|---|---|---|---|---|---|
| 0 | Contracts | 1-2 | ~8 | ~15 | Bus + Impulse/Impression protocol |
| 1 | **Manas** | 3-4 | ~8 | ~20 | Attention router, salience, focus |
| 2 | **Chitta** | 5-7 | ~12 | ~25 | 7-store memory, decay, reconsolidation |
| 3 | **Ahamkara** | 8-9 | ~8 | ~15 | Self model, preferences, identity |
| 4 | **Buddhi** | 10-12 | ~10 | ~20 | Reasoning engine, contradictions, confidence |
| 5 | **Karma + Sankalpa** | 13-15 | ~12 | ~20 | Action ledger, goals, learning loop |
| 6 | **Viveka + Sabha** | 16-18 | ~8 | ~15 | Ethics gate, multi-agent consensus |
| 7 | **Prana + Dhyana + Atman** | 19-21 | ~10 | ~15 | Runtime manager, focus mode, meta-cognition |
| 8 | **Living Loop** | 22-24 | ~5 | ~15 | Shravana-Manana-Nididhyasana wired end-to-end |
| 9 | **Indriya expansion** | 25-27 | ~10 | ~15 | File watcher, calendar, email, voice, vision |
| **Total** | | **~27 weeks** | **~91 files** | **~175 tests** | **Antahkarana Stack: living cognitive loop** |

---

## Success Criteria

1. **`sb ask` feels different.** Answers are colored by identity, weighted by attention, gated by confidence, and improved by past outcomes.
2. **Memory has texture.** Not all memories are equal — they have type, strength, importance, and decay. Unused knowledge fades; reused knowledge strengthens.
3. **The system learns.** Every action leaves a karma entry. Lessons feed back into chitta. Mistakes are not repeated.
4. **Identity is persistent.** The system knows who the user is, what they care about, and why something matters to them — across sessions.
5. **Contradictions surface.** When chitta holds conflicting information, Buddhi flags it instead of silently picking one.
6. **Ethics gate works.** Viveka blocks actions before they happen, not after. "Should I?" precedes "Can I?"
7. **Focus mode exists.** `sb dhyana start` creates uninterrupted deep work. Interrupts are buffered, not lost.
8. **The loop closes.** Capture → Reflect → Consolidate → Behavior Update is automatic for every important input.

---

## What This Is Not

- Not a rewrite. Every existing module continues to work.
- Not metaphysics in code. The Vedic labels are architectural metaphors that produce better software structure.
- Not LLM-dependent. Every layer has deterministic fallbacks. The system works offline.
- Not a database migration. New tables coexist. No data is deleted or moved.

The Antahkarana Stack turns SecondBrain from a tool collection into a cognitive architecture. The difference is the loop.
