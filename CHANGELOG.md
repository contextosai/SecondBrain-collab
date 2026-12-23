# Changelog

All notable changes to SecondBrain are documented here.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).
Versioning: [Semantic Versioning](https://semver.org/).

---

## [Unreleased]

### Brand reposition — "Memory that improves itself"

The Memory API tagline expands from "AI you can audit" to **"AI you can
audit. Memory that improves itself."** to surface the Antahkarana
cognitive stack and Autotune as first-class properties of the serving
path, not internal magic. The expansion lands now (not earlier) because
each layer's contribution is finally counter-instrumented and exposed at
`GET /v1/cognitive/uplift`, so the claim is measurable rather than
aspirational.

- README hero updated to lead with both halves of the tagline; new bullet
  pointing at `/v1/cognitive/uplift` and the Cognitive uplift section of
  `docs/QUALITY.md`
- `docs/MEMORY_API.md` lead expanded to name the layers (Chitta, Manas,
  Viveka, Karma, Autotune) and tie each to its counter

No code changed in this entry — it documents that the promise has caught
up with the implementation.

### Fixed
- `sb ask` with a model uses what the vault search finds. Once a vault had about ten memories, they filled the whole prompt and the model never saw a note
- `sb ask` without a model shows the section that answers the question, in full. It used to show a fixed window around the first matching word, then cut that at 240 or 300 characters (#10)
- Offline search gives the same results with and without ripgrep. Notes in gitignored folders are found, and one unreadable note no longer empties the results
- The reranker sees each passage under its document title and heading, so the right one of many similar notes is no longer pushed out of the top five. Scores are in [0, 1], as the Memory API contract says
- Recurring notes that open with the same lines are no longer merged into one search result
- `sb reindex`, MCP resource snapshots, prompt overrides and the agent's code tools work when the vault or project sits below a dot-folder, as `make setup` arranges
- `sb ingest` honours `ingest.skip_hidden`, so notes deleted into `.trash/` do not come back as memories
- `sb ingest` no longer files a copy of its own copies on every run
- `sb reindex verify` no longer reports skipped hidden files as drift that `repair` can never clear
- Facts taken from notes keep their numbers: "$1.5M" was stored as "$1"
- Questions containing "update" or "candidate" are no longer answered with a list of dates
- A default install prints one line about the missing reranker instead of a traceback, and install hints name `secondbrain-os`
- `sb ask` no longer repeats yesterday's answer after a note, the model or the date has changed. It also stored failures, so "model is not running" outlived the restart, and gave one provider's answer to another. `sb cache` now shows and clears the cache that `sb ask` uses
- Ingesting an edited note withdraws what its earlier version said. The old copy moves to `.trash`, unless you edited it, and facts no note states any more are marked forgotten
- The provider picked in `sb onboard` is the one that answers in `sb ask` and `sb chat`. `chat.default_provider` and `resilience.providers` fill each other in when only one is set
- `sb ask --provider ollama` uses the model set in `chat.default_model` when Ollama is the default provider. It asked for Ollama's built-in default, which may not be installed
- Planning and checking use the provider and model you chose
- `sb open-loops` keeps the bullet, indentation and line endings when it marks an item done, and no longer lists items from deleted notes
- A `#` comment in a code block no longer starts a new section
- `reranker_enabled: false`, `reranker_top_k_multiplier` and `SB_RERANKER` take effect, and Cohere and Voyage are no longer asked for the local model
- `/health` reports a plain install as healthy. It answered 503 without the optional vector search, and the Mac app took that for a stopped service
- In Claude Code, `secondbrain_ingest`, `secondbrain_meeting_extract` and `secondbrain_grounded_answer` return results instead of an internal error
- Meeting extraction reads "2026-01-05" and "9 March" as due dates, and does not split a sentence at "$1.5M"
- `sb ui-schema` works with Typer 0.26 and later
- The agent runs a project's tests with that project's own Python

---

## [0.5.0] — 2026-05-31

### Packaging — `secondbrain-os` on PyPI, slim by default

SecondBrain is now publishable as the **`secondbrain-os`** distribution
(`pip install secondbrain-os`). The bare `secondbrain` name is taken on PyPI by
an unrelated project, so the public install name is `secondbrain-os`; the import
package is unchanged (`from brain.sdk import SecondBrain`).

The base install is now the **light SDK + CLI + serving spine**. The heavy
local-first runtime pieces moved behind opt-in extras so `pip install
secondbrain-os` no longer pulls torch, gRPC, onnxruntime, and office-doc parsers
by default. `pip install "secondbrain-os[all]"` reproduces the previous
all-in-one install.

#### Changed — dependency layout

- **Base dependencies trimmed** from 37 to 25. The base install keeps the
  SecondBrain client, CLI (`sb`), MCP/agent-SDK plumbing, FastAPI serving spine,
  Markdown/PDF/HTML ingest, observability, and secrets.
- **New `[local]` extra** — the default local memory engine: `lancedb`,
  `pyarrow`, and the `sentence-transformers` embedder/reranker. Install this (or
  `[all]`) to run the full offline retrieval stack. The SDK still imports and can
  drive a remote SecondBrain server without it.
- **New extras** — `[adk]` (`google-adk`, `google-genai`), `[documents]`
  (`python-pptx`, `python-docx`, `ebooklib`, `openpyxl`), `[ollama]`,
  `[telegram]`, plus an aggregate **`[all]`** extra.
- `chromadb` moved from a base dependency to the existing `[chroma]` extra
  (LanceDB has been the default backend; the Chroma backend already guards its
  import and falls back to in-memory).

#### Added — PyPI metadata + typing

- Filled in `pyproject.toml` project metadata: `description`, `readme`,
  `authors`, `keywords`, trove `classifiers`, and `[project.urls]` so the PyPI
  page renders.
- Shipped `py.typed` markers for `brain.sdk` and `brain.agent_sdk` and the
  `Typing :: Typed` classifier so the public SDK is type-checkable by consumers.
- Version lookup in `brain/__init__.py` now resolves the `secondbrain-os`
  distribution name.

No runtime behavior changed; this release is packaging only. `requirements.txt`
tracks the slim base install and stays in sync with `[project.dependencies]`.

---

## [0.4.0] — 2026-05-08

### Memory API v1 — AI you can audit

The headline of this release. SecondBrain now ships a **Memory API** that
other agents (Claude Code, Cursor, Codex, ChatGPT, custom) plug into via
HTTP and MCP. Every memory-bearing response carries a `Citation` envelope
(`chunk_hash`, `source_path`, `anchor`, `text_span`, `score`, `retrieved_at`)
so callers can audit every claim back to the chunk that produced it. See
[`docs/MEMORY_API.md`](docs/MEMORY_API.md),
[`docs/PLUGGING_INTO_CLAUDE_CODE.md`](docs/PLUGGING_INTO_CLAUDE_CODE.md),
and the OpenAPI spec at [`contracts/memory_api_v1.yaml`](contracts/memory_api_v1.yaml)
with matching internal route and test names.

#### Added — Memory API spine

- **`Citation` envelope** in `brain/contracts/envelopes.py` — Pydantic model with `compute_chunk_hash()` matching the existing 16-hex chunk-hash convention
- **`chunk_hash` on `SearchResult`** — propagated through hybrid retrieval (vector + keyword + fallback paths)
- **Citation density gate** — `CitationEnforcementPlugin` enhanced with strict-mode gate; `GroundedEnvironment` auto-injects with `min_citations=1`; refusal marker on insufficient evidence
- **Cross-encoder reranker on by default** in `HybridRetriever` (`SB_RERANKER_DEFAULT=0` to opt out); graceful fallback if model load fails
- **Ingest-time chunk quality scoring** in `brain/ingest/quality.py` — deterministic 0–1 score from length, alpha density, link density, repetition, caps penalties
- **Semantic near-dup dedup** at ingest (cosine > 0.97, `SB_NEAR_DUP_THRESHOLD` env override)
- **Deterministic entity + relation extraction** in `brain/ingest/entities.py` — proper-noun phrases, URLs, code identifiers, issue refs; co-occurrence relations; persisted as `entities_json` / `relations_json` in vector store metadata
- **Entity-aware retrieval** — query-entity boost (1.3x default) + BFS depth-1 expansion via shared entities; `SB_ENTITY_BOOST` / `SB_ENTITY_EXPANSION` env opt-out
- **Memory promotion engine** in `brain/memory/promotion.py` — `PromotionPolicy` thresholds + pure rule functions + `PromotionEngine.run_pass`
- **Memory promotion storage adapters** in `brain/memory/promotion_adapters.py` — wrap `MemoryStore`; cross-session reference proxy for working; entity-overlap proxy or real `access_count` for episodic
- **Episodic access counters** — `006_episodic_access_counters.sql` migration; `MemoryStore.ee_touch_access(ids)` mirrors `ltm_touch_access`

#### Added — Memory API door (13 public HTTP routes + MCP parity)

- `POST /v1/memory/recall` — hybrid retrieval; results carry full Citation envelope
- `POST /v1/memory/ingest` — accepts `{path}` or `{content}`
- `POST /v1/memory/pack` — bounded `ContextPack` with layered citations from `ContextCompiler.compile_items()`
- `POST /v1/grounded/answer` — closed-corpus QA with citation_gate visibility + trajectory_id
- `POST /v1/grounded/eval` — nugget coverage + inline citation grading
- `GET  /v1/decisions` / `GET  /v1/decisions/{ref}` / `POST /v1/decisions` (idempotent) / `POST /v1/decisions/extract`
- `POST /v1/meetings/extract` — meeting copilot with synthetic `meeting://` citations on action items / risks / follow-ups
- `GET  /v1/open_loops` — TODO/OPENLOOP markers with citations
- `GET  /v1/audit/event_log` — events tail; trajectory replay via `?trajectory_id=`
- MCP tools `secondbrain_recall`, `secondbrain_grounded_answer`, `secondbrain_pack` now emit structured Citation envelopes alongside human-readable text
- Score normalisation at the Memory API boundary (sigmoid-squash for out-of-range cross-encoder logits) so the `[0, 1]` envelope contract is honest

#### Added — adoption

- **Multi-tenancy** behind `SB_MULTI_TENANT=1` flag — `brain/workspaces/` package: registry (SHA-256 token hashing, raw token never persisted), middleware (workspace_ctx ContextVar), idempotent legacy → `workspace=default` migration; CLI `sb workspace create / list / token issue / revoke / list`. Default off = byte-identical legacy behavior.
- **Docker quickstart** — multi-stage `Dockerfile` (CPU-only torch, 2.66 GB), `docker-compose.yml`, `.dockerignore`, `make quickstart-docker`, [`docs/getting-started/QUICKSTART_DOCKER.md`](docs/getting-started/QUICKSTART_DOCKER.md)
- **Eval harness expansion** — precision@k metrics + `RetrievalEvalRunner.to_memory_api_scorecard()`; `make eval-memory-api`
- **Published quality scorecard** in [`docs/QUALITY.md`](docs/QUALITY.md) — `nDCG@10 = 0.94`, `MRR = 0.94`, `recall@10 = 1.00` across 30 retrieval goldens

#### Added — earlier in cycle

- portable repo-local quickstart via `make setup`, `make doctor-local`, and `make demo-knowledge`
- synthetic `demo_vault/` for public demos and safe review
- `examples/custom_tool/` showing the minimal public tool-builder path
- OSS docs for public surface, runtime map, demos, specs, roadmap, and release review
- `brain/patterns/` — canonical agent patterns library: `ReActAgent`, `PlanAndExecuteAgent`, `ReflexionAgent`, `MultiAgentOrchestrator`, `RAGAgent`
- `examples/patterns/` — one runnable example per pattern
- `make quickstart` — zero-config demo that works offline with `LocalEchoProvider`
- PyPI publish workflow (`.github/workflows/publish.yml`) — triggered on version tags
- **Agent SDK extensions** — `SecondBrainRunner` in-process hooks (`event_log_hook`, `vault_audit_hook`, `content_safety_hook`, `default_hook_matchers`, `merge_hooks`), `AgentDefinition` loader (`load_claude_md_agents`), `fork_session`, `AskUserQuestion`; `sb sdk fork`

#### Changed

- `pytest` defaults now include `--timeout=60 --timeout-method=thread`; `pytest-timeout>=2.4.0` added to dev extras. Silent hangs become explicit failures.
- `docs/INDEX.md` regenerated to include the Memory API docs.
- `agent_harness_cmd`'s `traces list` / `traces show` renamed to `traces agent-list` / `traces agent-show` so they no longer shadow `brain/cli/traces.py`'s richer command set (`ids`, `coverage`, `correlation`, `tool-calls`, `events`, `replay`, `institutional-summary`, `run-graph`, `challenges`, `memory-proposals`, `policy-decisions`, `approvals`, `gate`).
- `scripts/bootstrap-config` now supports overriding starter `state_dir`, `vault`, and `prompts_dir`
- `sb doctor` now reports state-directory writability more clearly
- README and getting-started docs now lead with the repo-local public quickstart
- generated `site/` output is no longer tracked in git; docs builds remain local artifacts

#### Fixed

- `.dockerignore` no longer excludes the `brain/state/` Python package (was causing crash-loop at container start)
- `brain/cli/run_pattern.py` now passes `trace_event_type="run.task_graph"` to `_execute_task_graph` (was a missing required kw-only arg)
- `tests/infra/test_integrations_stack_smoke.py` updated to use app-scoped Dify env vars (`SB_DIFY_APP_QA_ASSISTANT_API_KEY`)
- `brain/serve/routers/memory_api_v1.py` uses `vector_store(settings)` / `file_hash_store(settings)` from `brain.serve.services` instead of importing `brain.cli._factory` (`serve-no-cli` architecture rule)
- `tests/voice/test_voice_ptt.py::test_records_and_stops_on_key_release` marked `@pytest.mark.timeout(180)` — it legitimately takes ~72s

---

## [0.3.0] — 2026-03-15

### Added
- **Antahkarana Stack** — 12-layer Vedic cognitive architecture (`brain/antahkarana/`): Prana, Indriya, Dhyana, Manas, Ahamkara, Sankalpa, Buddhi, Viveka, Sabha, Karma, Chitta, Atman; central bus + cognitive loop; 86 tests
- **Travel Antahkarana Bridge** — all 12 layers wired to the cognitive travel agent; `sb travel meditate`; 51 tests
- **Grounded Reasoning** — KARL-inspired closed-corpus QA (`brain/grounded/`): multi-step retrieval loop, nugget/citation grading, trajectory replay, 5 eval families; 45 tests
- **Superpowers** — Claude Code and Codex CLI bridges (`brain/superpowers/`) with vault context injection; `sb claude run`, `sb codex run`; 43 tests
- **Data Agent** — semantic-first answer pipeline (`brain/data_agent/`): intent classification → 6-layer context retrieval → ExecutionGuard SQL → LLM synthesis with transparency fields (plan, assumptions, corrections, sources); 34 tests
- **Kernel Integration** — `ExecutionGuard` and `WorkflowRunner` accept `KernelRunContext`; dual-track budget accounting (tool calls + LLM latency)
- **Ollama Provider** — local model inference via `OllamaProvider`; `SB_OLLAMA_MODEL`, `SB_OLLAMA_HOST` env vars; 42 tests
- **Eval harness upgrades** — `schema_contains` assertion fixed for empty result sets; `columns` parameter added to `evaluate_assertions()`
- **Agentic parity upgrades** — parallel wave execution (`ThreadPoolExecutor`), constitutional critic, Anthropic streaming (`generate_stream()`), thinking budget (`RunBudget.thinking_budget_tokens`), vision tool (`vision.analyze`)
- **Marketing Agent** — 8 deterministic sub-agents for guardrailed campaign planning (`brain/marketing/`); 51 tests
- `sb data-agent ask|plan|save-learning|status` — Data Agent CLI
- `sb grounded answer|eval|synth|replay` — Grounded Reasoning CLI
- `sb claude run|review|check`, `sb codex run|review|check` — Superpowers CLI
- `sb antahkarana status|process|focus|chitta|goals|karma|self|dhyana` — Antahkarana CLI
- `sb travel meditate` — cognitive travel planning with Antahkarana bridge
- Workflow templates: `context_qa`, `data_summary`, `eval_scorecard`
- Eval goldens: 7 SQL golden cases in `brain/evals/goldens/`

### Fixed
- `decision-extract` crash on directory input — added `is_dir()` guard
- `research summarize <file>` — Typer positional arg conflict; `query` changed to `--query`
- Meeting owner detection — added `_NL_OWNER_PATTERN` for natural-language phrasing ("Name will...")
- `tools-audit run_query` primitive missing — `duckdb_query` mapped in `tool_catalog.py`
- Anthropic 400 credit error now raises `ProviderUnavailableError` (triggers failover)
- `mcp list --json` missing `host_protocol_version` field
- `mcp call --args-json` unrecognized option name — alias added

---

## [0.2.0] — 2026-01-20

### Added
- **SecondBrain Kernel** (`brain/kernel/`) — OS-layer for all agents: `RunContext`, `ToolSpec`/`ToolResult`, `ToolRegistry`, `ToolExecutor` (policy-enforced, traced, retrying), `ToolPolicy`, `MemoryBundle` (working/episodic/durable); 100 tests
- **Meeting Copilot Agent** v1.1 — LLM-directed tool-calling loop with deterministic fallback; 42 tests
- **MeetingCopilotAgent** v1.0 — sequential 5-tool pipeline (action items, risks, follow-ups, owners)
- **Notion toolset** — `notion_search`, `notion_get_page`, `notion_query_database`, `notion_push_page`, `notion_add_comment`
- `sb kernel info|namespaces|tools` — Kernel CLI; 13 tests
- `sb meeting extract` — Meeting Copilot CLI with `--provider`, `--model`, `--json` flags
- `sb marketer plan` — Marketing Agent CLI
- Provider fallback chain — `ProviderChain` with per-provider cooldown, mid-stream safety, rate-limit respect
- Antahkarana WAL mode, time-series indexes, dedicated `antahkarana.db`
- `sb doctor` — antahkarana DB health checks

### Fixed
- `_KNOWN_PROVIDERS` now imported dynamically in agentic CLI (future providers auto-included)
- Model priority for Ollama: `SB_OLLAMA_MODEL > passed model > DEFAULT_OLLAMA_MODEL`

---

## [0.1.0] — 2025-11-01

### Added
- Initial release — local-first cognitive runtime
- `sb ingest`, `sb ask`, `sb pack`, `sb open-loops`, `sb open-loops-fix`, `sb decision-extract`
- 6-layer Context Pyramid (MEMORY, INSTITUTIONAL, ANNOTATION, CODE, USAGE, RUNTIME)
- Hybrid retrieval (semantic + keyword, layer-weighted)
- Multi-format ingest: Markdown, PDF, Word, PowerPoint, HTML, EPUB, CSV, Excel
- Workflow engine — YAML-defined pipelines with policy enforcement and audit
- Golden eval harness
- `brain/decisions/` — decision catalog with namespace validation
- Long-term memory with episodic events, decay, dedup, synthesis
- OpenTelemetry tracing + metrics, SQLite trace store
- Provider support: OpenAI, Anthropic, Gemini (via REST), LocalEcho fallback
- `sb chat` — interactive REPL with tool-calling
- `sb serve` — FastAPI daemon
- Apple Mail / Calendar / Reminders integration
- MCP — governed Model Context Protocol layer
- Connectors — GitHub, Jira, Sentry, calendar, email, chat

[Unreleased]: https://github.com/contextosai/SecondBrain-collab/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/contextosai/SecondBrain-collab/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/contextosai/SecondBrain-collab/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/contextosai/SecondBrain-collab/releases/tag/v0.1.0
