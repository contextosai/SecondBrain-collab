# SecondBrain CLI Guide

This guide covers the main command families that are current in the live `sb` CLI.

## Purpose

- Help operators and contributors find the right command surface quickly.
- Show the normal path from setup into the daily operator loop.
- Point back to command help for exact flags and newer subcommands.

## Who This Is For

- local operators using SecondBrain as a daily CLI
- contributors verifying current behavior against the repo
- automation authors building on top of `sb`

## Prerequisites

```bash
git clone https://github.com/contextosai/SecondBrain.git
cd SecondBrain
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip setuptools wheel
pip install -e ".[dev]"
```

Use Python 3.11 or newer. If plain `python3` is older, create the virtualenv
with a newer binary such as `python3.12`, or run
`make setup PYTHON_BIN=/path/to/python3.12`.

Optional provider setup lives in [../getting-started/provider-keys.md](../how-to/provider-keys.md).

## First Session

```bash
sb onboard
sb doctor
sb --help
```

From there, the usual operator loop is:

```bash
sb home
sb today
sb capture note "Remember this"
sb inbox brief
sb meeting prep
sb ask "What changed this week?"
sb chat
```

`sb today` is now the main daily operator brief. It surfaces continuity and suggests concrete next commands such as `sb meeting prep`, `sb inbox brief`, or `sb projects brief <project_id>` based on the current state. `sb today --json` now also includes a top-level `operator_snapshot` section that matches the exported operator-state contract.

`sb today` now also renders a `WORK GRAPH PRIORITIES` block in deterministic mode and exposes a top-level `work_graph` payload in `--json`, so the ranked “what matters now” view is visible in the main daily brief instead of living only under `sb ops`. That brief now also breaks out `PEOPLE FOCUS`, `INBOX REPLY LOOPS`, and `ACTIVE DRAFTS`, so “who is waiting on me?” and “which inbox loops already have drafts?” are visible without opening separate subcommands.

If `scoring.llm_rerank_enabled=true`, the final Work Graph priority order can also be reranked by the configured/default LLM provider using a bounded candidate set plus Antahkarana context. The deterministic ranking still builds the graph first and remains the fallback when the reranker is unavailable.

The Work Graph now also derives durable email-thread `conversations` from inbox threads and drafts. `sb today` and `sb ops snapshot` surface these `ACTIVE CONVERSATIONS`, so the operator view tracks one stable conversation object per reply loop instead of making you mentally join thread IDs, draft IDs, and governed send actions.

The operator recommendations shown by `sb home`, `sb today`, `sb ops snapshot`, and `sb proactivity review` now prefer the ranked Work Graph when it is available, so the suggested next command tracks the same priority model that powers the daily brief. `sb home` now also shows dedicated `Inbox Reply Loops` and `People Focus` tables alongside the ranked Work Graph, so the landing screen reflects real reply debt and follow-through risk rather than only generic recommendations.

`sb ops snapshot` now also includes a people-aware `waiting_on` view inside the Work Graph, so ownership and follow-through risk show up as explicit operator signals instead of staying buried in commitment text or governed-action metadata.

Active drafts now participate in that same model. Inbox reply drafts and other unsent drafts surface in the Work Graph, show up in `sb ops snapshot`, and can drive recommendations such as `sb drafts show <draft_id>` instead of requiring you to remember draft IDs or manually inspect the drafts folder.

Unread inbox threads now participate as well. `sb inbox brief` exposes whether a thread still needs a reply, already has a reply draft, or already has a queued send approval, and the Work Graph can recommend `sb drafts inbox-reply <message_id>` directly when inbound mail is waiting on you.

That inbox state now also uses real Gmail thread history when available, so reply status is not inferred only from local drafts. If the latest thread message is already outbound, SecondBrain can treat the loop as already replied and carry thread size / latest-direction into the Work Graph conversation record.

SecondBrain now also derives lightweight conversation-scoped commitments from outbound email promises such as “I’ll send the updated timeline by Friday.” These stay attached to the email conversation object and show up in `sb today` / `sb ops snapshot` before they are promoted into the durable commitments system.

Use `sb inbox promote-commitments` to promote those inferred email promises into real durable commitments with conservative dedupe by conversation and title. Once promoted, they stop showing up as unresolved inferred `conversation_commitments` in the Work Graph and instead participate in the normal commitments and reminder flow. When those promoted email commitments are due soon, the Work Graph now surfaces them as `conversation_followthrough`, and `sb commitments remind-conversations` can bulk-queue the governed reminder actions for them. If you already know you want that follow-through path, `sb inbox promote-commitments --queue-reminders` can create the durable commitments and queue the reminder approvals in one pass.

If `memory.llm_extraction=true`, inbox thread extraction can also use the default LLM provider plus a light Antahkarana context pass to infer outbound commitments from email threads more robustly than the rule-based fallback alone. The rule path still remains as the safe fallback when the provider or cognitive layer is unavailable.

Meeting-origin commitments now participate in that same ranked follow-through loop. Due-soon meeting commitments surface as `meeting_followthrough` in the Work Graph, and their persisted provenance (`meeting_engine`, `extraction_mode`, `extraction_confidence`) is available to both deterministic ranking and the optional LLM reranker.

When the UI has no fresh cognitive run to summarize, the daily recommendation fallback now prefers forward-looking open loops over regret-derived `Corrective:` lessons, so retrospective karma cleanup stays visible without taking over the main Daily cockpit recommendation.

The operator snapshot now carries a `commitments` section, and `sb today` renders open commitments directly instead of treating scheduled tasks as the only execution state.

The operator loop now also surfaces pending governed approvals, including queued draft sends, so approval work shows up in `sb today` and `sb ops snapshot` instead of living only under `sb actions`.

The heartbeat path now consumes the same operator snapshot. Even without LLM synthesis, `sb heartbeat run --dry-run` can surface stale commitments, pending approvals, the decision watchlist, and recommended next steps from the same shared state used by `sb home`, `sb today`, and `sb proactivity review`.

`sb onboard` and `sb doctor` now point back into this same operator loop. They still recommend `sb ingest` or `sb context index` when local knowledge readiness is missing, but they no longer treat those as the only normal first step.

## Knowledge And Context

Use these commands to capture and compile local knowledge:

```bash
sb capture note "Remember this"
sb capture file path/to/doc.pdf
sb capture web https://example.com/spec --note "review later"
sb capture meeting --title "Sprint Sync" --file transcript.md
sb capture status
sb knowledge shravan add "I learned ..." --source book --title "..."
sb knowledge manan reflect <shravan_id>
sb knowledge nididhyasan implement <manan_id>
sb knowledge status
sb knowledge review --weekly
sb ingest <path>
sb ingest-pipeline <path>
sb ingest-refresh
sb context index
sb context sources
sb context compile "query"
sb context annotate
sb context cards
```

Notes:

- `sb capture ...` is the canonical front door for note, file, web, meeting, and clipboard capture.
- `sb knowledge shravan add` starts a source-aware intake record with authority, lineage, trust, freshness, relevance, and open questions.
- `sb knowledge manan reflect` turns intake into claims, questions, counterpoints, connections, resolved understanding, and principles.
- `sb knowledge nididhyasan implement` converts reflected understanding into a habit, task, rule, checklist, project, or principle with a practice loop.
- `sb knowledge status` and `sb knowledge review --weekly` show maturity gaps across captured, reflected, and practiced knowledge.
- Legacy top-level commands such as `sb note`, `sb clip`, and `sb watch` still work for compatibility.
- `sb ingest` is the standard path for files and folders.
- `sb ingest-pipeline` runs the explicit add -> normalize -> score -> promote flow.
- `sb index` is an alias for `sb context index`.
- `sb context sources` shows which files or persisted records contributed items to the offline context index.
- `sb context compile` previews the refined runtime context for a query.

Use these commands to enrich and inspect the context graph:

```bash
sb graph build
sb graph enrich
sb graph query "type:Decision"
sb graph show <node_id>
```

Notes:

- `sb graph enrich` adds structured project, decision, commitment, and governed-action relationships to the local graph.
- This gives the graph a stronger product role: project continuity, downstream execution linkage, and decision-to-commitment traces.

See [../guides/ingest-and-context.md](../how-to/ingest-and-index.md) for the operational details.

## Embeddings

Use these commands to inspect, benchmark, and migrate the retrieval embedding
backend:

```bash
sb embeddings list
sb embeddings probe "sample text"
sb embeddings benchmark --providers bge-m3,hash --json
sb embeddings benchmark --memory-fixture brain/autotune/fixtures/memory_retrieval.core.json --providers bge-m3,hash --json
sb embeddings benchmark --memory-fixture data/memory-benchmarks/locomo/locomo10.json --memory-suite locomo --max-cases 500 --providers voyage,openai,bge-m3 --json
sb embeddings migrate --to bge-m3
```

Notes:

- `sb embeddings benchmark` still accepts JSONL retrieval goldens via `--goldens`.
- `--memory-fixture` converts synthetic, LoCoMo, LongMemEval, or BEAM memory
  benchmark cases into an in-memory turn corpus, then reports recall@5/10,
  nDCG@10, MRR, index latency, and p50/p95 query latency for each provider.
- Use public embedding leaderboards such as MTEB/BEIR/MIRACL to shortlist
  models, then use memory fixtures to choose the provider that works best on
  SecondBrain's long-conversation retrieval workload.
- API embedding providers are explicit opt-in. `auto` remains local-first so
  provider keys configured for chat do not silently add embedding cost.

See [../embeddings.md](../explanation/embeddings.md) for provider setup and evaluation
details.

## Meetings

Use these commands to extract or close meeting work:

```bash
sb meeting prep
sb meeting prep "Customer Review" --project-id <project_id>
sb meeting extract transcript.md
sb meeting close transcript.md --meeting-title "Sprint Sync" --project alpha
sb decisions meeting transcript.md --engine local
```

Notes:

- `sb meeting prep` is the operator-facing pre-read: it selects an upcoming meeting, pulls recent attendee mail, and can layer project continuity when a project is supplied.
- `sb meeting extract` is the lighter-weight extraction path for summaries, actions, risks, and follow-ups.
- `sb meeting close` is the operator-facing closure path that persists decision artifacts, follow-up artifacts, scheduled tasks, durable commitments, and governed outbound actions when A2A pings are requested.
- Meeting-origin commitments now also persist extraction provenance such as `meeting_engine`, `extraction_mode`, `extraction_confidence`, and evidence text, so Work Graph and downstream follow-through logic can distinguish local-agent vs ADK/LLM-derived meeting commitments.
- `sb decisions meeting` remains the lower-level power-user surface over the same persisted workflow.
- `sb decisions retrospective` reviews whether a persisted decision is aging well by checking linked commitments, governed actions, and recent meeting activity.

## Projects

Use these commands to manage and reconstruct project continuity:

```bash
sb projects create "Alpha"
sb projects create "Alpha" --instructions "Answer for the launch team"
sb projects knowledge add <project_id> ./vault/alpha.md --title "Alpha brief"
sb projects members add <project_id> alice@example.com --role can_edit
sb projects context <project_id>
sb projects status <project_id>
sb projects brief <project_id>
```

Notes:

- `sb projects brief <project_id>` is the continuity view for “where did we leave this?”
- Project workspaces also carry project-specific instructions, curated knowledge sources, member access metadata, and linked chat sessions.
- `knowledge_mode=retrieval` compiles query-relevant snippets from project knowledge sources for project-scoped chat turns.
- Serve API callers can send `X-SB-Person-ID` to apply project member roles: `can_use` may view/chat, while `can_edit`/`owner` may update workspace metadata.
- It composes project metadata, workspace context, linked commitments, linked tasks, recent decisions, and recent meeting-closure records when those are tied to the project.

## Workforce

Use these commands to run declarative teams of local background-agent roles:

```bash
sb workforce list
sb workforce show portfolio_scouts
sb workforce lint
sb workforce capabilities --json
sb workforce templates --json
sb workforce validate --file ./my_workforce.yaml --json
sb workforce create --file ./my_workforce.yaml --json
sb workforce enable portfolio_scouts --json
sb workforce disable portfolio_scouts --json
sb workforce run portfolio_scouts --dry-run --json
sb workforce run portfolio_scouts --project <project_id> --no-detach --json
sb workforce deploy portfolio_scouts --json
sb workforce dashboard --workforce portfolio_scouts --json
sb workforce lessons list --workforce portfolio_scouts --status proposed --json
sb workforce lessons promote <lesson_id> --json
sb workforce proposals list --workforce portfolio_scouts --status proposed --json
sb workforce proposals review <proposal_id> --json
sb workforce proposals reject <proposal_id> --json
```

Notes:

- `portfolio_scouts` is the proof workflow. Additional built-ins cover customer
  success, daily briefs, context gardening, quality review, integration health,
  and release readiness.
- Workforces are local-only and review-first in v1. They generate artifacts,
  role runs, lesson proposals, and review proposals rather than silently sending
  or publishing.
- `sb workforce deploy <id>` creates or updates the managed recurring session
  automation for the workforce schedule.
- `sb workforce capabilities` and `sb workforce templates` back the guided
  authoring UI.
- `sb workforce validate` validates YAML without writing it; `create` writes a
  validated local overlay under `~/.secondbrain/workforces/`.
- `sb workforce enable` and `disable` toggle registry availability without
  deleting built-in or overlay specs.
- The web UI exposes the same surface under **Workforces**.
- See [../guides/workforce.md](../how-to/workforces.md) for operator usage and
  [../builders/workforce-specs.md](../builders/workforce-specs.md) for authoring
  specs.

## Commitments

```bash
sb commitments list
sb commitments show <commitment_id>
sb commitments remind <commitment_id>
sb commitments remind-conversations
sb commitments remind-meetings
sb commitments done <commitment_id>
sb commitments update <commitment_id> --status in_progress
```

Notes:

- `sb commitments ...` is the first-class surface for durable follow-up state.
- Commitments can link back to scheduled tasks, but they preserve richer origin context such as meeting source and project linkage.
- `sb commitments remind <commitment_id>` queues a governed reminder action tied back to the commitment, so approvals and execution history stay attached to the same follow-up record.
- `sb commitments remind-conversations` bulk-queues reminder approvals for promoted email-origin commitments that are due soon or overdue, so email promises can re-enter the same governed follow-through loop without manual triage one commitment at a time.
- `sb commitments show <commitment_id>` now includes linked governed actions when they exist.
- `sb commitments remind-meetings` bulk-queues reminder approvals for due-soon meeting-origin commitments, so meeting follow-through can re-enter the same governed reminder loop as email-origin promises.

## Drafts

```bash
sb drafts list
sb drafts meeting-followup --to "team@example.com"
sb drafts meeting-followup "Sprint Sync" --to "team@example.com" --project-id <project_id>
sb drafts inbox-reply "customer review" --query "label:important newer_than:7d"
sb drafts project-update <project_id> --to "stakeholders@example.com"
sb drafts decision-memo "rollout scope" --to "leaders@example.com"
sb drafts send <draft_id> --governed
sb drafts approvals
sb drafts approve-send <action_id>
sb drafts show <draft_id>
sb drafts history <draft_id>
sb drafts requeue-send <draft_id>
sb drafts send <draft_id> --dry-run
```

Notes:

- `sb drafts meeting-followup ...` is the first productized writing flow on top of the operator shell.
- It composes the latest persisted meeting closure, extracted commitments, open questions, and optional project continuity into a reusable message draft.
- `sb drafts inbox-reply ...` turns Gmail thread context into a reusable reply draft and logs it through the same governed action ledger.
- `sb drafts project-update ...` turns project continuity into a reusable stakeholder update draft, using the same project brief data already available to the operator shell.
- `sb drafts decision-memo ...` turns a persisted catalogued decision into a reusable memo with rationale, alternatives, and source context.
- `sb drafts send <draft_id> --governed` queues approval-backed delivery as a `draft_send` governed action instead of sending immediately.
- `sb drafts approvals` and `sb drafts approve-send ...` provide a draft-specific approval surface over queued send actions.
- `sb drafts approvals` now includes a short preview of each queued draft body, so approval triage does not require opening every draft individually.
- `sb drafts show <draft_id>` now also surfaces any linked governed send actions, including approval status and execution result when present.
- `sb drafts history <draft_id>` now shows the full governed send history for one draft, including approval decisions and rationales.
- `sb drafts requeue-send <draft_id>` creates a fresh approval-backed send after the latest governed send was denied, while refusing to duplicate an already-pending approval.
- `sb drafts list` now includes a compact delivery summary for governed sends, including lifecycle hints such as `sent_via_governed` or `queued_for_approval [2 attempts, requeued, 1 denied]`.
- Draft creation is also logged into the governed action ledger as a `draft_create` record.

## Governed Actions

```bash
sb actions list
sb actions list --status pending_approval
sb actions show <action_id>
sb actions approve <action_id>
sb actions deny <action_id>
```

Notes:

- `sb actions ...` is the audit and approval surface for governed execution records.
- `sb meeting close --a2a-pings` now writes governed outbound-action records instead of sending blindly.
- `sb actions approve <action_id>` now also executes queued `draft_send` actions, which send the draft and move it to `sent/`.
- `sb actions approve <action_id>` also executes queued `commitment_reminder` actions, which publish a governed follow-up ping and update the linked commitment state.
- `sb actions approve <action_id>` refuses already-resolved actions, so repeat approvals do not duplicate sends, pings, or other side effects.
- If a supported approval-backed execution fails after approval, the governed action is marked `failed` with failure metadata for audit instead of staying pending.
- `sb actions show <action_id>` now includes an inline preview for queued `draft_send` actions, so operators can review recipient, subject, and a short body excerpt before approving.
- `sb actions show <action_id>` now also includes linked commitment details when the action is tied to a commitment.
- In `partner` mode, outbound A2A pings auto-execute and are still logged; in lower proactivity levels they stay `pending_approval` until approved.

## A2A

Use these commands when you want to inspect or operate the local agent-to-agent queue directly:

```bash
sb a2a publish planner researcher "Summarize latest release notes"
sb a2a execute <message_id>
sb a2a consume researcher
sb a2a ack <message_id> --result-json '{"status":"done"}'
sb a2a nack <message_id> --error "transient failure"
sb a2a get-task <task_id> --json
sb a2a list-tasks --status TASK_STATE_WORKING --json
sb a2a cancel-task <task_id> --json
sb a2a subscribe <task_id> --json
sb a2a status --json
sb a2a dlq --json
sb a2a replay-dlq --message-id <message_id> --to-agent researcher_retry --json
sb a2a push-config-create <task_id> --url https://client.example.com/a2a/webhook --json
sb a2a push-configs <task_id> --json
sb a2a cards --json
sb a2a card-upsert agent.research.v1 "Research Agent" \
  --capabilities-json '["summarize","retrieve"]' \
  --endpoint internal://a2a/research
```

Notes:

- `sb a2a publish` still enqueues into the local SQLite-backed queue, but JSON responses now include a projected `context_id` and `task_id` so the queue envelope can be mapped onto A2A task semantics.
- `sb a2a execute <message_id|task_id>` runs the local worker path for a queued task when the target resolves to a registered local agent.
- `sb a2a consume --json` now returns both the local queue message and its projected A2A `task` shape.
- `sb a2a get-task`, `list-tasks`, `cancel-task`, and `subscribe` expose the local task-oriented A2A operations on top of the queue-backed binding.
- `sb a2a push-config-*` manages persisted task webhook configuration objects, and those configs now drive best-effort outbound webhook delivery on task updates.
- `sb a2a card-upsert` still accepts a simple `--capabilities-json` array for convenience, but those labels are now stored as A2A `skills` on the card rather than as a flat custom list.
- Local-only cards use `internal://...` endpoints and advertise `SECOND_BRAIN_LOCAL` as their binding so they are not confused with a public A2A JSON-RPC endpoint.
- `--via-adk` remains optional best-effort relay behavior. It requires the Google ADK A2A extras and compatible `a2a` SDK dependencies in the runtime environment.

To expose the local daemon as a protocol A2A edge, start `sb serve`. The optional gRPC listener is a SecondBrain Struct binding, not the standard A2A `GRPC` binding:

```bash
sb serve --port 8765 --grpc-port 50051
```

When `--grpc-port` is enabled, the well-known A2A gateway card advertises `https://secondbrain.local/a2a/bindings/grpc-struct/v1` alongside the standard HTTP+JSON and JSON-RPC bindings.

## Serve Token

Use `sb serve-token` to manage the local bearer token for `sb serve`, the web
UI, and Docker Compose without exposing the secret by default:

```bash
sb serve-token status
sb serve-token init
sb serve-token rotate
sb serve-token show --create
eval "$(sb serve-token env)"
```

Notes:

- `status` prints path, active source, fingerprint, file mode, and warnings, but
  never prints the token.
- `init` creates `serve_auth.json` with owner-only `0600` permissions if a
  strong token does not already exist.
- `rotate` writes a new token to `serve_auth.json`; restart `sb serve` or
  Docker Compose after rotation.
- `show` and `env` are the intentional secret-output paths for scripts.
- `SB_SERVE_TOKEN` in the shell overrides `serve_auth.json` for daemon startup.

## Inbox And Calendar

Use these commands to turn Gmail and calendar state into one operator briefing:

```bash
sb inbox brief
sb inbox brief --query "label:important newer_than:7d"
sb inbox brief --days 3 --all
sb gmail list --query "is:unread" --max 10
sb gcal events --days 7
```

Notes:

- `sb inbox brief` is the high-level operator surface for email plus upcoming meeting context.
- It composes Gmail and Google Calendar into one view and reports disabled or failing sources inline.
- `sb gmail ...` and `sb gcal ...` remain the lower-level connector-first surfaces.

## Operator Snapshot

Use this command when you want the current operator-state contract behind `sb home` and `sb today`:

```bash
sb ops snapshot
sb ops snapshot --json
```

Notes:

- `sb ops snapshot --json` is the machine-readable operator-state surface.
- It includes readiness, shared operator context, the ranked `work_graph`, stale commitments, dormant projects, a decision watchlist, pending approvals, recent denials, and the currently recommended actions.
- `sb home` and `sb today` are now thin operator views over the same underlying snapshot primitives.

When you want the ranked graph directly, use:

```bash
sb ops work-graph
sb ops work-graph --sync --json
```

## Proactivity

```bash
sb proactivity get
sb proactivity set advisor
sb proactivity review
sb proactivity review --json
```

Notes:

- `sb proactivity review` is the high-signal proactive loop surface for stale commitments, dormant projects, pending approvals, and recent denials.
- It also surfaces a decision watchlist, so decision-quality follow-through is visible without jumping straight into a retrospective command.
- It is designed to back stronger automation and heartbeat workflows without making those automations guess at operator state.

## Command Routing

Use `sb route` when you want the CLI to translate a natural-language intent into the best matching command surface:

```bash
sb route "what should I do next today"
sb route "prepare me for my next meeting"
sb route query "show me commands for project continuity"
```

Notes:

- `sb route "<query>"` is now the preferred direct form.
- `sb route query "<query>"` remains available for compatibility.

## Answers And Analysis

There are two main answer surfaces:

```bash
sb ask "What changed this week?"
sb data-agent ask "How many workflow runs failed in the last 7 days?"
sb data-agent plan "Summarize recent automation failures"
sb data-agent status
```

Use `sb ask` for the default grounded answer path. Use `sb data-agent` when you want explicit plan/debug output, better analytical routing, or readiness inspection.

When local context is sparse, these answer surfaces now point you toward `sb capture ...` for quick context and only recommend `sb ingest` or `sb context index` when those are the actual missing readiness steps.

## Reflection

```bash
sb reflect
sb reflect --period 7
sb reflect --no-llm
sb reflect --apply
```

Notes:

- `sb reflect` now reviews not just cognitive state, but also execution health.
- The deterministic reflection includes open commitments, stale commitments, pending approvals, recent denials, dormant projects, and decision-risk context when those signals are present.
- `sb reflect --apply` still stores reflection lessons back into memory; it does not mutate commitments or governed actions directly.

The scheduled heartbeat path now consumes the same operator snapshot and proactive loop signals:

```bash
sb heartbeat run --dry-run
```

Notes:

- The heartbeat fallback briefing now includes stale commitments, pending approvals, the decision watchlist, and recommended next steps when those signals are present.

Decision retrospectives are now available separately when you want a decision-specific review instead of a period summary:

```bash
sb decisions retrospective
sb decisions retrospective <decision_id>
sb decisions retrospective --project Alpha --json
```

Notes:

- This surface links persisted decisions to downstream commitments, governed actions, and recent meetings.
- It is the starting point for broader decision-retrospective intelligence rather than a replacement for `sb reflect`.

## Trust And Privacy

```bash
sb privacy audit
sb privacy audit --json
sb privacy audit --approval-mode read_only --fail-on-risk
sb explain-permissions
sb explain-permissions --json
sb permissions --check ingest --args-json '{"path":"vault"}'
```

`sb privacy audit` is the trust posture snapshot. It inspects local data roots,
effective permission and approval modes, provider-key locations, web/connector/MCP
configuration, approval ledgers, pending governed actions, consent counts, and the
configured agent tool-surface. It is offline and read-only; it does not call
providers, connectors, MCP servers, or web endpoints.

`sb explain-permissions` explains how the current permission mode maps to the
newer approval-mode aliases:

- `read_only` -> `plan`: read-only inspection; writes blocked.
- `safe` -> `ask`: writes require confirmation or approval.
- `full` -> `auto_edit`: local writes can run automatically, while dangerous
  shell commands still pass hard safety checks.

## Interactive Chat

```bash
sb chat
sb chat --resume
sb chat --agent-profile execution --permission-mode ask
sb chat --project <project_id>
sb chat --provider openai --model gpt-5.5
sb chat --tool-set connectors --tool-set mcp
sb chat --chat-mode plan
sb chat --sandbox read-only --ask-for-approval never --print "inspect only"
sb chat --print --output-format codex-json "summarize the repo"
sb chat --think-level medium --reflect-every 3
sb chat --health-policy pause --health-max-total-tokens 50000
sb chat --quota-policy approval --quota-max-session-tokens 50000
sb quota status --session <session_id> --json
```

`sb chat` is the broadest interactive runtime surface:

- local retrieval by default
- optional provider overrides
- permission-mode gating for tools
- safe Codex-compatible sandbox/approval aliases for read-only and supervised runs
- session persistence and resume
- project workspace scoping with instructions, knowledge, and linked sessions
- optional tool-set narrowing
- optional failover, voice, and subagent features
- enforced local health policies for runtime, token, cost, context, loop, and tool-risk budgets
- shared quota accounting for token, cache-token, cost, and context-pressure ledgers
- Codex-shaped JSONL print output via `--output-format codex-json`

See [../guides/chat.md](../how-to/chat.md) for the full usage model.

## Conversation Improvement

Use the improvement surface to replay a single stored session, score it with both deterministic evals and an LLM judge, and iterate on the underlying prompt lane until the configured thresholds are met or attempts are exhausted:

```bash
sb improve conversations session <session_id>
sb improve conversations session <session_id> --provider openai --attempts 4
sb improve conversations session <session_id> --metric-threshold 90 --judge-threshold 90 --json
```

Notes:

- This workflow is session-scoped. It does not rewrite historical chat messages.
- The stopping rule requires both thresholds to pass: deterministic score and LLM judge average.
- The implementation is provider-agnostic, but OpenAI-backed judging is the recommended path for best results.
- Synthetic guards still run by default through `general_chat` with the `smoke` pack.

## Workflows And Tasks

Workflow specs live in committed and overlay paths and are managed through `sb workflow`:

```bash
sb workflow list
sb workflow show <workflow_id>
sb workflow lint
sb workflow run <workflow_id> --input key=value
sb workflow enable <workflow_id>
sb workflow disable <workflow_id>
sb workflow schedule "Follow up on incident"
sb workflow tasks
sb workflow automations create "Morning Review" --prompt "Review open loops" --schedule "interval:3600"
sb workflow automations list
sb workflow automations run --due-only
```

See [../guides/workflows.md](../how-to/workflows.md) for file locations and execution behavior.

Task workspace management now lives under `sb tasks workspace`:

```bash
sb tasks workspace prepare <task_graph_id>
sb tasks workspace show <task_graph_id>
sb tasks workspace list
sb tasks workspace status [task_graph_id]
sb tasks workspace promote <task_graph_id>
sb tasks workspace promote <task_graph_id> --require-review --reviewed-by <name>
sb tasks workspace promote <task_graph_id> --apply --yes
sb tasks workspace cleanup <task_graph_id>
```

These commands prepare, inspect, audit, promote, or clean isolated task workspaces backed by temp copies or git worktrees, depending on the current repo state. `status` reports path health, git cleanliness, candidate commits, and whether a committed candidate worktree is ready for promotion. `promote` is a dry-run by default, can require an explicit reviewer marker with `--require-review`, and requires `--apply --yes` before it fast-forwards the base repo.

Agent-harness receipts are inspectable through JSON-first trace commands:

```bash
sb traces list --json
sb traces show <trace_id> --json
sb checkpoint path/to/file --json
sb rewind <checkpoint_id> --yes --json
sb verify verification-plan.json --json
```

Use these when you need the durable run envelope behind chat, task, checkpoint,
verification, background-session, or direct harness execution.

## Integrations And Automations

Registry-backed sync jobs live under `sb integrations`, while lifecycle utilities live under `sb automations`:

```bash
sb plugins list
sb plugins show teams
sb plugins tools teams
sb plugins status teams
sb plugins validate teams
sb plugins disable teams
sb plugins enable teams
az login
sb teams login
export TEAMS_GRAPH_CLIENT_ID=<app-client-id>
sb teams device-login
sb teams auth
sb teams status
sb teams auth-doctor
sb teams bot-status
sb teams bot-manifest --app-id <bot-app-id> --json
sb teams joined-teams
sb teams channels <team_id>
sb teams channel-messages <team_id> <channel_id>
sb teams channel-message <team_id> <channel_id> <message_id>
sb teams channel-replies <team_id> <channel_id> <message_id>
sb teams chat-message <chat_id> <message_id>
sb teams resolve-users "Ada"
sb teams resolve-team "Launch"
sb teams resolve-channel <team_id> "General"
sb teams resolve-chat "Launch planning"
sb teams planner-plans <team_id>
sb teams planner-buckets <plan_id>
sb teams planner-tasks <plan_id> --all-pages
sb teams planner-task <task_id>
sb teams planner-task-details <task_id>
sb teams create-planner-task <plan_id> <bucket_id> "Follow up"
sb teams update-planner-task <task_id> --title "Renamed"
sb teams update-planner-task-details <task_id> --description "Details"
sb teams delete-planner-task <task_id>

sb integrations list
sb integrations show <integration_id>
sb integrations sync <integration_id>
sb integrations sync-all
sb integrations run-due
sb integrations health

sb automations list
sb automations run --due-only
sb automations health
sb automations doctor
```

Related command families:

- `sb plugins` for declarative capability manifests and side-effect metadata
- `sb teams` for Microsoft Graph-backed Teams reads, target resolution, dry-run write previews, explicit CLI sends, and Teams gateway adapter diagnostics
- `sb apple` for local Apple Mail, Calendar, and Reminders surfaces
- `sb mcp` for governed MCP discovery and execution
- `sb connectors` for saved auth profiles and connector tooling

See [../guides/plugins.md](../how-to/plugins.md) and
[../guides/integrations.md](../how-to/integrations-overview.md).

## Memory

Persistent memory operations live under `sb memory`:

```bash
sb memory list
sb memory search "rollback"
sb memory context "sprint planning"
sb memory evidence search "sprint transcript"
sb memory evidence show <evidence_id>
sb memory review-list
sb memory stats
sb memory evals
sb memory benchmark generate --suite synthetic --style longmemeval --cases 25 --out out/memory-benchmark.json
sb memory benchmark datasets list
sb memory benchmark datasets download --suite locomo --out data/memory-benchmarks
sb memory benchmark run --dataset-path out/memory-benchmark.json --top-k 10,20,50 --json
sb memory benchmark report --run-id <eval_run_id> --json
sb memory timeline
```

This surface supports CRUD, review queues, source evidence recall, maintenance,
consolidation, export/import, working-memory inspection, and isolated memory
benchmark runs for synthetic, LoCoMo-shaped, LongMemEval-shaped, and BEAM-shaped
local fixtures. See [../guides/memory.md](../how-to/memory.md).

External public benchmark data is operator-supplied by path, not downloaded by
ordinary `run` commands. Use the explicit dataset utility first:

```bash
sb memory benchmark datasets download --suite locomo --out data/memory-benchmarks
sb memory benchmark datasets download --suite longmemeval --variant longmemeval-s --out data/memory-benchmarks
sb memory benchmark datasets download --suite beam --variant beam-100k --out data/memory-benchmarks

sb memory benchmark run --dataset-path data/memory-benchmarks/locomo/locomo10.json --top-k 10,20,50,200 --json
sb memory benchmark run --dataset-path data/memory-benchmarks/longmemeval/longmemeval_s_cleaned.json --top-k 10,20,50,200 --json
sb memory benchmark run --dataset-path data/memory-benchmarks/beam/100K --max-cases 400 --top-k 10,20,50,200 --json
```

`sb memory benchmark run` defaults to `--suite auto`; downloaded dataset
manifests, known benchmark paths, and synthetic fixture payloads are detected
automatically. Use an explicit `--suite` value when you want to override that.

The durable-session surface also exposes a governed sleep-time lane:

```bash
sb sessions start "Review recent history and propose durable memory updates" --sleep-time
sb sessions start "Run the long agent task" --max-retries 1 --expires-at 2099-01-01T00:00:00+00:00
sb sessions pause <session_id>
sb sessions resume <session_id>
sb sessions automations create "Nightly Memory Pass" \
  --prompt "Review recent history and propose durable memory updates" \
  --schedule "interval:1800" \
  --sleep-time
```

Those runs emit explicit background checkpoints and enqueue candidate
durable-memory updates into the memory review queue instead of applying them
directly.

## Skills

Procedural memory lives under `sb skills` as filesystem/versioned `SKILL.md`
bundles. The native registry records each skill's version, examples, tests,
trust level, required tools, safety class, performance stats, content hash, and
path so repeatable expertise can be routed without bloating prompts.
Selected skills can also carry small markdown/plain-text files under
`rules/`; those files are bundled into the selected skill context while
`references/`, `assets/`, and `scripts/` remain available for explicit
linked-file reads.

```bash
sb skills validate --strict
sb skills create research-brief --description "Use when preparing a research brief."
sb skills registry-refresh --json
sb skills registry-export --json
sb skills docs-write
```

The generated skill reference lives at [skills.md](skills.md).

## Project Mode

Project-mode scaffolding and clean handoff utilities live under `sb project`:

```bash
sb project init demo
sb project init demo --dry-run
sb project enhance --dry-run
sb project upgrade --dry-run
sb project status
sb project finalize "finish planner cleanup" \
  --trace-id trace_123 \
  --quality-run-id quality_123 \
  --replay-case-id replay:trace:123 \
  --verify "pytest -q tests/test_project_mode.py"
sb agentic run "finish planner cleanup" --commit-gate
```

Use `sb project init` once per repo to create `.sb/`, `features.json`,
`progress.md`, and `behavior_replay.yaml`. `--dry-run` previews the files before
writing them. `sb project enhance` and `sb project upgrade` backfill missing
additive scaffold files without touching user-edited files. `sb project
finalize` then runs the project smoke command when configured, appends a
progress entry, records supplied runtime/quality evidence, and either commits
the touched files or stashes them on failure.

## Quality Control Plane

Use `sb quality` as the primary observability and evals operator surface:

```bash
sb quality summary
sb quality runs
sb quality show trace:<trace-id>
sb quality suites
sb quality replay-cases
sb quality replay-create --trace-id <trace-id>
sb quality promote-replay replay:trace:<trace-id>
sb quality gate --surface retrieval
sb quality harness audit --json
sb quality harness review --role reliability --changed-only --json
sb quality harness scan --changed-only --json
sb quality harness process --json
sb quality harness revalidate --json
sb quality harness enrich --json
sb quality harness status --json
sb quality harness export --format json
sb quality harness gc --last 7d --json
```

This command group materializes a unified view across traces, runtime judge events, deterministic eval suites, grounded trajectories, autotune runs, improvement reports, private replay-case promotion, and offline operating-harness checks. See [../guides/quality-control-plane.md](../how-to/quality-control.md).

Autotune run history also exposes Meta-Harness-style experience artifacts:
`sb autotune experience list <lane>`, `show <lane> <run-id>`,
`frontier <lane>`, and `context <lane>`. These commands inspect the persisted
candidate directories containing score files, proposal metadata, diffs, source
snapshots, and per-case traces used to build proposer context.

Use `sb autotune bench antahkarana_loop --pack smoke --json` to run the
Antahkarana-wide cognitive-loop evaluator. That lane mutates only
`brain/antahkarana/tuning.yaml` during actual runs, scoring attention
restraint, full-loop completion, safety blocking, and trace completeness across
Prana, Manas, Buddhi, Bhava Monitor, Viveka, Karma, Chitta, and Atman.

`sb quality harness audit` includes docs hygiene for agent-operability: `AGENTS.md`
routing, docs-index freshness, active plan lifecycle shape, MkDocs nav coverage,
and component test-entrypoint coverage.

Harness review roles are `reliability`, `security-policy`, `runtime-contract`,
`frontend-ux`, `docs-help`, and `test-strategy`. Harness commands are
offline-safe and advisory by default.

The persisted harness pipeline adds stage commands under the same group:
`scan`, `process`, `revalidate`, `enrich`, `status`, and `export`. Use
`--matchers` with comma-separated matcher ids, `--filter` for path narrowing,
`--limit` for bounded runs, and `--json` for machine output. `export --format
md-dir --output <dir>` writes one Markdown file per finding.

## Model-Developer Diagnostics

These JSON-first surfaces expose why the model used context, how runtime events
flowed, which provider actually answered, and what governance would do before a
side effect runs:

```bash
sb context compile "How should I handle this?" --json
sb context doctor --json
sb context doctor --write-rank-hints --json
sb context doctor --cleanup-rank-hints --json
sb context doctor --cleanup-rank-hints --apply --json
sb sessions show <session-id> --json
sb sessions branch <session-id> --from-checkpoint 1 --goal "retry narrower" --json
sb sessions recover <session-id> --action resume --json
sb quota status --session <session-id> --json
sb policy simulate --command "rm -rf out" --approval-mode safe --json
sb approvals ledger --json
sb providers matrix --json
sb providers routes --json
sb memory review-summary --json
```

`sb context compile --json` now includes `provenance_records`. `sb sessions
show --json` includes normalized `runtime_events` and recovery hints. Memory
review JSON keeps durable writes conservative by showing provenance,
confidence, contradiction flags, and evidence refs before approval or apply.
`sb context doctor --write-rank-hints` persists pruning signals from stale,
missing, duplicate, or low-value context so retrieval ranking can penalize or
exclude those sources on later context compilation.
`sb context doctor --cleanup-rank-hints` is dry-run-first: it previews which
managed context-doctor hints have resolved and would be removed from active
ranking. Add `--apply` to rewrite the active hint file and archive removed hints
under local state; it does not delete vault, memory, or source content.

## Troubleshooting And Validation

Useful health and validation commands:

```bash
sb doctor
sb quality summary
sb quality gate --surface all
sb providers health
sb data-agent status
sb dev review
sb agents instructions --json
sb agents registry-snapshot --persist --json
sb skills registry-refresh --json
sb skills registry-export --json
sb eval artifact-run path/to/output.json --json
sb eval artifact-report --json
sb mcp adapters --json
```

When docs drift from implementation, trust the command help first:

```bash
sb <command> --help
sb <group> <subcommand> --help
```

## Related Guides

- [../guides/chat.md](../how-to/chat.md)
- [../guides/ingest-and-context.md](../how-to/ingest-and-index.md)
- [../guides/memory.md](../how-to/memory.md)
- [../guides/quality-control-plane.md](../how-to/quality-control.md)
- [../guides/workflows.md](../how-to/workflows.md)
- [../guides/integrations.md](../how-to/integrations-overview.md)
- [../explanation/architecture.md](../explanation/architecture.md)
