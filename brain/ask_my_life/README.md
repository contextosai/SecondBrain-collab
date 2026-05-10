# Ask My Life — Antahkarana-Powered Briefing

> "Give me a 90-second briefing: who is this person, what did we decide last time, what's pending, and what should I ask next?"

**Ask My Life** is SecondBrain's chief-of-staff feature. Before any important moment — a call, a meeting, a presentation, an interview — it compiles everything you know into a single-screen briefing grounded in your own notes, with live enrichment from Apple Mail and Calendar. Every briefing flows through the Antahkarana cognitive stack for memory recall, goal alignment, and reasoning.

---

## Architecture

| Phase | Layer | What happens |
|---|---|---|
| 1. Cognitive | **Antahkarana pre-processing** | Full 12-layer cognitive loop: Prana → Indriya → Dhyana → Manas → Buddhi → Viveka — scores salience, recalls past memories (Chitta), aligns with goals (Sankalpa), gates ethics (Viveka) |
| 2. Retrieval | **Vault** | Hybrid search (semantic + keyword) over your vault: notes, docs, decisions, open loops |
| 3. Enrichment | **Apple Mail/Calendar** | Local-first via native macOS provider: upcoming calendar events, mail from local FTS5 index, open reminders — no cloud API needed |
| 4. Synthesis | **LLM** | One call → 90s briefing + last interactions + decisions + open loops + risks + N questions |
| 5. Post-processing | **Karma → Chitta → Atman** | Record briefing outcome, consolidate into episodic memory, meta-cognitive reflection |

### Mail search strategy

Mail enrichment uses a tiered approach to stay fast (no 30s osascript waits):

| Tier | When | Method | Speed |
|---|---|---|---|
| 1. Local FTS5 index | Always tried first | `search_local_mail_index()` — SQLite FTS query against pre-built cache, scoped to preferred account | Instant (<50ms) |
| 2. Native osascript | Index empty + person name detected | `search_mail(person_name)` via JXA subprocess | Slow (5-30s) |
| 3. Skip | Index empty + generic prompt | No mail search — calendar + vault is enough | Instant |

**To populate the index** (needed for tier 1):

```bash
sb apple index rebuild --days 30
```

This caches mail metadata + body text into a local SQLite FTS5 table. After that, `sb brief` mail lookups are instant.

### Provider selection

`sb brief` forces the **native** Apple provider (AppleScript/JXA) and bypasses MCP entirely. The MCP stdio subprocess has a 5s timeout that is too slow for interactive briefing use. Calendar events are always fetched via native provider.

---

## CLI usage

```bash
# Basic: pre-call briefing
sb brief "I have a call with Alice in 10 minutes"

# Custom question count
sb brief "Board presentation on Q3 results" --questions 5

# Retrieval only (no LLM — fast, offline)
sb brief "Interview with Bob" --no-llm

# Skip Apple enrichment (vault-only)
sb brief "Call with Alice" --no-apple

# Show Antahkarana layer detail
sb brief "Call with Alice" --show-layers

# JSON output with full cognitive trace
sb brief "Call with Alice" --json --trace

# Save to file
sb brief "Call with Alice" --json --output alice_brief.json
```

### Options

| Flag | Default | Description |
|---|---|---|
| `--questions, -q` | 7 | Number of suggested questions |
| `--top-k, -k` | config | Vault retrieval chunk count |
| `--no-llm` | off | Retrieval-only mode (no synthesis, no questions) |
| `--no-apple` | off | Skip Apple Mail/Calendar/Reminders enrichment |
| `--show-layers` | off | Show Antahkarana cognitive layer detail |
| `--trace` | off | Include full cognitive trace in JSON output |
| `--json` | off | Output as JSON instead of Rich panel |
| `--output, -o` | — | Write output to file |

---

## Output format

```
Live sources: ● Apple Calendar (3 items)  ● Apple Mail (5 items)  ● Apple Reminders (2 items)
Antahkarana: confidence=0.78 | salience=0.65 | strategy=synthesize | impressions=12

Who / What:  Alice Chen — VP Engineering, Acme Corp

90-second briefing
Alice is VP Eng at Acme. Last meeting (Jan 15) we agreed on API v2 scope.
She requested a budget decision by end of Feb. The migration timeline is the
main open loop — she wants a firm date.

Last interactions
  1. 2026-01-15: API v2 kickoff — agreed scope, Alice to sign off [meeting_notes.md#jan15]
  2. 2026-02-10: Email "Re: migration timeline" — she's blocked on our decision [apple_mail]

Decisions
  • API v2 scope locked (Jan 15)
  • Budget under review — pending Finance sign-off

Open loops
  • Migration timeline: need firm date by Feb 28

Questions to ask
  1. What's blocking the migration go/no-go on your side?  (high) [one_way] [meeting_notes.md]
  2. Has Finance approved the expanded budget?  (high) [two_way]
  3. When will the API be ready?  (low) (I couldn't find this—ask to fill the gap)

Couldn't find in your notes — ask these
  • What is the current status of the legal review?
    No notes found on vendor contract legal review.

Sources
  meeting_notes.md, budget_notes.md, alice_profile.md, apple_mail
```

With `--show-layers`:
```
Antahkarana Layer Detail
  Recalled memories:
    - Past meeting with Alice on Q2 goals
  Goal alignment:
    - Ship API v2 by Q2
  Identity: current_themes=engineering leadership, product roadmap
  Ethics: {cleared: true, concerns: []}
  Karma ID: karma_abc123
  Atman: {meta_score: 0.82, suggestion: "good recall coverage"}
```

---

## Data model

```python
class BriefingPack:
    intent: str                            # The moment prompt
    summary_90s: str                       # 90-second briefing text
    who: str                               # Who/what this is about
    last_interactions: list[InteractionPoint]
    decisions: list[str]
    open_loops: list[str]
    risks: list[str]
    suggested_questions: list[SuggestedQuestion]
    gaps: list[GapSuggestion]
    citations: list[str]
    live_sources: list[LiveSource]         # Apple Mail, Calendar, Reminders
    cognitive: CognitiveMeta               # Antahkarana trace

class CognitiveMeta:
    trace_id: str                          # Unique trace for this briefing
    confidence: float                      # Buddhi's confidence (0-1)
    strategy: str                          # "direct_answer", "synthesize"
    salience_score: float                  # Manas attention score
    memory_recalled: list[str]             # Chitta memories surfaced
    goal_alignment: list[dict]             # Sankalpa goal matches
    karma_id: str | None                   # Action record ID
    atman_report: dict | None              # Meta-cognitive reflection
```

---

## Prerequisites

1. **Apple Mail & Calendar** must be running on macOS with your Exchange account synced
2. **Automation permission** — macOS will prompt for osascript access to Mail.app and Calendar.app on first use
3. **Mail index** (recommended) — run `sb apple index rebuild --days 30` once to populate the local FTS5 cache for instant mail search

---

## Smoke test

```bash
# Populate mail index first (one-time)
sb apple index rebuild --days 30

# Retrieval-only (fast, no API key needed)
sb brief "team sync tomorrow" --no-llm

# Full briefing (requires LLM provider)
sb brief "I have a call with Alice in 10 minutes" --questions 7

# With cognitive detail
sb brief "Call with Alice" --show-layers
```

---

## Event log

Every briefing is logged as `ask_my_life.briefing_built` in the event log:

```json
{
  "event_type": "ask_my_life.briefing_built",
  "inputs": {
    "intent": "Call with Alice",
    "top_k": 20,
    "live_sources": ["apple_calendar", "apple_mail"],
    "trace_id": "a1b2c3d4e5f6"
  },
  "outputs": {
    "fact_count": 12,
    "questions_count": 7,
    "gaps_count": 2,
    "live_items": 8,
    "cognitive_confidence": 0.78,
    "cognitive_strategy": "synthesize"
  }
}
```
