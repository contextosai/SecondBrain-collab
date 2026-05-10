# `brain/work_graph`

Personal Work Graph service for SecondBrain.

This package is the first vertical slice of a broader idea:

- one ranked view of what matters now
- built from projects, commitments, tasks, approvals, open loops, events, and active code focus
- optionally projected into the shared graph tables so other surfaces can traverse the same state
- optionally reranked by the default/default-configured LLM with Antahkarana guidance when
  `scoring.llm_rerank_enabled=true`

## Current Surface

- [service.py](/opt/SecondBrain/brain/work_graph/service.py): `WorkGraphService`

## Current Behavior

`WorkGraphService` can:

- build a ranked snapshot from:
  - active projects
  - open and stale commitments
  - pending tasks
  - pending / denied governed actions
  - vault open loops
  - upcoming events
  - the active `RunContext.working_set`
- sync that state into the shared graph tables with nodes such as:
  - `Project`
  - `Commitment`
  - `Task`
  - `Action`
  - `Person`
  - `OpenLoop`
  - `Event`
  - `WorkFocus`
  - `CodeFile`
  - `CodeSymbol`

It also derives a `people_focus` / `waiting_on` slice so surfaces can answer
questions like “who am I blocked on?” or “who owns the risky follow-through?”

Active drafts are now included too:

- active inbox replies and other unsent drafts appear as `draft_followup` items
- draft creation/send actions carry resolved target person metadata
- the graph projects `Draft` nodes plus `draft_for_person` / `sends_draft` edges

Unread inbox threads are now included as first-class state too:

- unread threads appear as `InboxThread` graph nodes
- threads waiting for a reply surface as `inbox_thread` ranked items
- recommendations can route directly to `sb drafts inbox-reply <message_id>`
- when a reply draft already exists, the thread and draft are linked
- sender identity is resolved through `PeopleGraphService` even before a draft exists
- gathering inbox state now warms the graph so unread threads become durable nodes

The service now also derives first-class `Conversation` rows and graph nodes for
email reply loops:

- one stable conversation object is derived from thread/message/draft identity
- `InboxThread`, `Draft`, and governed `Action` nodes link into that conversation
- CLI surfaces can render `ACTIVE CONVERSATIONS` without reconstructing joins on the fly
- Gmail thread extraction contributes message-count, participants, and latest-direction
  metadata when available, so the conversation state reflects the real thread, not
  just local draft state
- when `memory.llm_extraction` is enabled, inbox thread extraction can use the default
  LLM provider plus a light Antahkarana context pass to infer outbound commitments
  before falling back to the deterministic rule extractor
- meeting-origin commitments now also carry extraction provenance such as
  `meeting_engine`, `extraction_mode`, `extraction_confidence`, evidence text, and
  commitment keywords into durable commitment metadata and projected `Commitment`
  graph nodes
- when `scoring.llm_rerank_enabled` is enabled, the top work-graph candidates can be
  reranked by an LLM with Antahkarana context before final operator surfaces render
- lightweight `ConversationCommitment` nodes are derived from outbound follow-up promises
  in thread history and linked back to the conversation and person
- `sb inbox promote-commitments` can promote those inferred promises into durable
  commitments; promoted items are marked back onto the conversation state and stop
  counting as unresolved inferred commitments in the ranked Work Graph
- `sb inbox promote-commitments --queue-reminders` can also queue the approval-backed
  reminder actions for due-soon promoted promises in the same pass
- once promoted, due-soon email-origin commitments surface as `conversation_followthrough`
  ranked items so operator surfaces can route directly into governed reminders
- `sb commitments remind-conversations` bridges those promoted email promises back into
  the normal approval-backed `commitment_reminder` loop in bulk
- due-soon meeting-origin commitments now surface as `meeting_followthrough` ranked items,
  carrying meeting engine + extraction confidence so operator surfaces and reranking can
  treat them as provenance-aware follow-through work

## Current Entry Points

- CLI:
  - `sb ops work-graph`
  - `sb ops work-graph --sync --json`
  - `sb ops snapshot` now includes a `work_graph` section
  - `sb today` now surfaces ranked priorities from `work_graph`, plus explicit people/inbox/draft sections
  - `sb home` now surfaces `Inbox Reply Loops` and `People Focus` directly from `work_graph`
- Agent tools in the `projects` tool set:
  - `work_graph_snapshot`
  - `work_graph_sync`

## Runtime Warmth

The graph projection is now warmed automatically on common mutation paths:

- `ProjectStore.create_project()` / `update_project()`
- `ProjectStore.create_task()` / `update_task()`
- `ProjectStore.create_commitment()` / `update_commitment()`
- `GovernedActionStore.create_action()` / `update_action()`

These hooks are best-effort. They keep the graph fresh for user-facing surfaces
like `sb today` and `sb ops snapshot`, but they do not block the underlying
mutation if projection fails.

## Why This Exists

The goal is to move SecondBrain away from “chat plus retrieval” and toward a
durable, ranked commitment engine.

This slice does not yet make the Work Graph the sole source of truth, but it
does establish the first shared query + projection surface that other
subsystems can build on.
