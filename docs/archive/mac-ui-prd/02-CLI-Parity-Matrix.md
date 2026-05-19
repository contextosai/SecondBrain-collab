# CLI Parity Matrix

Source of truth: `brain/ui_schema/cli_schema.json` generated from recursive CLI help (`sb ui-schema`).

- Total CLI commands mapped: **219**
- Command groups discovered: **34**

## Parity SLA

1. `sb ui-schema --write-default` is required whenever CLI help/flags/subcommands change.
2. CI gate: `tests/infra/test_cli_schema_sync.py` fails if generated schema drifts from committed schema.
3. UI command palette and command runner must load `/cli/schema` at runtime and render all schema commands.
4. If schema load fails, UI falls back to Raw mode (`sb ...`) with warning banner and link to diagnostics.

## Matrix

| Command path | Description | Primary UI entrypoint | Secondary entrypoint | Risk level | Requires approval? |
|---|---|---|---|---|---|
| `sb a2a ack` | Acknowledge a message as complete. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb a2a card-upsert` | Insert or update an A2A agent card. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb a2a cards` | List registered A2A agent cards. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb a2a consume` | Consume the next pending message for an agent. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb a2a dlq` | Show dead-lettered A2A messages. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb a2a nack` | Mark a message failed and requeue or move it to DLQ. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb a2a publish` | Publish a message to the local A2A queue. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb a2a replay-dlq` | Replay dead-lettered A2A messages back to the pending queue. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb a2a status` | Show queue health and status counts. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb agents build-adk` | Generate an ADK-native multi-agent builder blueprint and scaffold. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb agents list` | List available agent profiles. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb approve` | Shortcut for `sb tasks approve`. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb ask` | Answer a question grounded in vault content with citations. | Chat > Toolbar actions / Session list | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb automations cleanup` | (see CLI help) | Operations > Automations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb automations doctor` | (see CLI help) | Operations > Automations / Health | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb automations failures` | (see CLI help) | Operations > Automations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb automations fix` | (see CLI help) | Operations > Automations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb automations fixes` | (see CLI help) | Operations > Automations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb automations health` | (see CLI help) | Operations > Automations / Health | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb automations list` | (see CLI help) | Operations > Automations / Health | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb automations pause` | (see CLI help) | Operations > Automations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb automations remove` | (see CLI help) | Operations > Automations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb automations resume` | (see CLI help) | Operations > Automations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb automations run` | (see CLI help) | Operations > Automations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb automations runs` | (see CLI help) | Operations > Automations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb automations test` | (see CLI help) | Operations > Automations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb backup` | Create a timestamped backup of the SecondBrain state directory. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb brain chief list` | List persisted chief-of-staff notes. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb brain chief run` | Generate proactive chief-of-staff notes. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb brain dream` | Run a dream cycle to discover cross-session insights. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb brain evolve` | Derive strategy adjustments from unapplied feedback. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb brain feedback` | Record user feedback for strategy improvement. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb brain insights` | List discovered insights. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb brain research-queue enqueue` | Enqueue a research task manually. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb brain research-queue list` | List autonomous research queue items. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb brain research-queue run` | Process due autonomous research queue items. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb chat` | Start interactive chat REPL with local retrieval and optional web search. | Chat > Toolbar actions / Session list | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb classify` | Shortcut for `sb tasks classify`. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb code analyze` | Analyze code structure: functions, classes, imports, complexity. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb code generate` | Generate code using the coder agent (supervised). | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb code refactor` | Propose refactoring for a file (supervised). | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb config edit` | Open the configuration file in $EDITOR. | Settings > Environment / policy | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb config init` | Generate a starter config.yaml with documented defaults. | Settings > Environment / policy | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb config path` | Print the configuration file path. | Settings > Environment / policy | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb config set` | Update a single configuration value in the YAML file. | Settings > Environment / policy | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb config show` | Display all effective configuration values with their source. | Settings > Environment / policy | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb connectors auth-list` | List saved auth profiles for HTTP/OpenAPI/SaaS tools. | Settings > Environment / policy | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb connectors auth-show` | Show one saved auth profile. | Settings > Environment / policy | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb connectors auth-set` | Create or update a saved auth profile. | Settings > Environment / policy | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb connectors auth-test` | Send a test request through a saved auth profile. | Settings > Environment / policy | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb connectors auth-delete` | Delete a saved auth profile. | Settings > Environment / policy | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb connectors export-events` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb connectors replay-events` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb decision-extract` | Extract decisions and action items from a markdown file. | Home > Quick Actions | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb decisions emit` | Emit a runtime decision record. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb decisions extract` | Extract decision records into the local decision catalog. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb decisions keys` | List all known runtime decision keys. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb decisions list` | List catalogued decisions. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb decisions meeting` | Extract decisions/actions/questions from a meeting transcript. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb decisions namespaces` | Show the canonical decision-key namespace registry. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb decisions policy-list` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb decisions policy-upsert` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb decisions show` | Show full details of a runtime decision record. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb decisions stats` | Show statistics for a decision key. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb dev review` | Run formatting, lint, type checks, and tests with prioritized findings. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb diff` | Show git diff for a repository path. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb doctor` | Check your SecondBrain environment and show actionable fixes. | Settings > Environment / policy | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb eval` | Run regression suite and write a markdown report. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb explain` | Shortcut for `sb tasks explain`. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb export-pack` | Export a context pack in JSON or Markdown format. | Context Packs > Pack list/editor | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb gateway approvals expire` | Expire stale pending approval requests. | Approvals > Inbox / detail pane | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb gateway approvals requests` | List approval requests. | Approvals > Inbox / detail pane | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb gateway approvals revoke` | Revoke an approval rule. | Approvals > Inbox / detail pane | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb gateway approvals rules` | List active approval rules. | Approvals > Inbox / detail pane | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb gateway doctor` | Run gateway preflight diagnostics. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb gateway events approvals` | List recent approval lifecycle events. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb gateway events diagnostics` | List recent runtime diagnostics events. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb gateway events errors` | List recent runtime/heartbeat error events. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb gateway events export` | Export incident-related events as JSONL. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb gateway events summaries` | List recent system summary events. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb gateway identity link` | Create or update an identity mapping. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb gateway identity list` | List identity mappings. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb gateway identity unlink` | Remove an identity mapping. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb gateway init` | Scaffold gateway config, agents, constitution, and heartbeat stubs. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb gateway outbound list` | List outbound deliveries. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb gateway outbound purge` | Delete old terminal outbound rows. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb gateway outbound retry` | Requeue failed outbound deliveries. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb gateway run` | Run gateway service with configured channels. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb graph build` | Build local context graph from markdown vault content. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb graph query` | Query local context graph. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb graph show` | Show a graph node with neighbors. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb identity link` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb identity mint` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb identity neighbors` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb identity parse` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb identity people-prune` | Dry-run or delete stale low-signal people graph rows and orphan graph artifacts. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting with `--apply` | Yes (default policy) |
| `sb ingest` | Ingest markdown/pdf/text files into the local knowledge store. | Home > Quick Actions | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb ingest-repo` | Clone a git repository and ingest its documentation files. | Home > Quick Actions | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb integrations add-github` | (see CLI help) | Operations > Integrations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb integrations add-inbox` | (see CLI help) | Operations > Integrations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb integrations add-mcp` | (see CLI help) | Operations > Integrations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb integrations daemon` | (see CLI help) | Operations > Integrations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb integrations github-backfill` | (see CLI help) | Operations > Integrations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb integrations github-poll` | (see CLI help) | Operations > Integrations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb integrations github-webhook` | (see CLI help) | Operations > Integrations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb integrations health` | (see CLI help) | Operations > Integrations / Health | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb integrations list` | (see CLI help) | Operations > Integrations / Health | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb integrations pause` | (see CLI help) | Operations > Integrations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb integrations reset-cursor` | (see CLI help) | Operations > Integrations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb integrations resume` | (see CLI help) | Operations > Integrations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb integrations run-due` | (see CLI help) | Operations > Integrations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb integrations runs` | (see CLI help) | Operations > Integrations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb integrations show` | (see CLI help) | Operations > Integrations / Health | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb integrations sync` | (see CLI help) | Operations > Integrations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb integrations sync-all` | (see CLI help) | Operations > Integrations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb integrations test` | (see CLI help) | Operations > Integrations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb integrations watch` | (see CLI help) | Operations > Integrations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb mcp call` | Call one approved MCP tool through the governed execution layer. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb mcp compile-resource` | Fetch an MCP resource and compile it into durable local context. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb mcp discover` | Discover normalized MCP tools/resources/prompts for one server. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb mcp doctor` | Validate MCP config and check enabled server reachability. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb mcp explain` | Show normalized metadata, policy interpretation, and exposure status for one capability. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb mcp approvals list` | List remembered MCP approvals or session decisions. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb mcp approvals explain` | Show one approval-memory record with scope, fingerprint, and usage details. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb mcp approvals revoke` | Revoke one remembered MCP approval. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb mcp score capabilities` | Show MCP capability quality scoreboards derived from traces. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb mcp score servers` | Show MCP server reputation scoreboards. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb mcp exposure explain` | Explain adaptive MCP capability exposure for a task. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb mcp eval run` | Run MCP effectiveness eval scenarios and persist a report. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb mcp eval report` | Show the latest MCP eval report and recommendations. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb mcp feedback record` | Record MCP task outcome feedback tied to one session and its used capabilities. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb mcp feedback recent` | Show recent MCP task outcome feedback rows. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb mcp report snapshot` | Materialize an MCP intelligence snapshot under local state. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb mcp report latest` | Show the latest MCP intelligence snapshot paths. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb mcp quarantine` | Manually quarantine one MCP server. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb mcp unquarantine` | Remove a manual quarantine from one MCP server. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb mcp pin-capability` | Pin one MCP capability so exposure prefers it. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb mcp ban-capability` | Ban one MCP capability from planner exposure and execution. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb mcp unban-capability` | Remove a manual ban from one MCP capability. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb mcp read-resource` | Read one approved MCP resource and optionally ingest it into local context. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb mcp servers` | List configured MCP servers with trust and compatibility status. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb mcp warmup` | Warm enabled MCP servers via discovery and health checks. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb memory add` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb memory approve` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb memory consolidate` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb memory context` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb memory decay` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb memory dedup` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb memory delete` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb memory edit` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb memory episodes` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb memory events` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb memory export` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb memory import` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb memory list` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb memory maintenance` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb memory merge` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb memory pin` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb memory search` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb memory show` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb memory stats` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb memory synthesize` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb memory unpin` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb memory working` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb models` | List available models for a provider using provider APIs where possible. | Settings > Environment / policy | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb ontology glossary-add` | Add or update a single glossary term. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb ontology glossary-list` | List all glossary terms. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb ontology glossary-search` | Search glossary by term or alias. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb ontology list` | List all registered entity types and relations. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb ontology seed` | Seed all entity types, relations, and glossary terms from canonical definitions. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb ontology show` | Show details for a single entity type including its relations. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb open-loops` | Scan vault for TODO/OPENLOOP markers and output a prioritized list. | Home > Quick Actions | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb pack` | Generate a versioned Context Pack for the given intent. | Context Packs > Pack list/editor | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb permissions` | Show effective policy mode/rules and optionally evaluate one capability. | Settings > Environment / policy | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb plan` | Shortcut for `sb tasks plan`. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb policy` | Shortcut for `sb tasks policy`. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb projects create` | Create a new project. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb projects list` | List all projects. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb projects status` | Show project status. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb projects update` | Update a project. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb prompt` | Preview the generated system prompt for debugging. | Chat > Toolbar actions / Session list | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb registry diff` | Diff two snapshots in the same scope. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb registry list` | List persisted registry snapshots. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb registry promote` | Promote one snapshot to another snapshot name (default: active). | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb registry set` | Write/update a registry snapshot from file payload. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb registry show` | Show one registry snapshot payload. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb reindex` | Clear all embeddings and file hashes, then re-ingest from scratch. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb research brief` | Generate a daily 'What Matters' brief from configured sources. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb research compare` | Compare two documents. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb research prototype` | Analyze a paper/blog and generate a prototype plan. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb research summarize` | Summarize a document. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb resume` | Shortcut for `sb tasks resume`. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb run` | Shortcut for `sb tasks run`. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb schema deprecate` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb schema list` | List all registered schemas, optionally filtered by namespace. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb schema register` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb schema show` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb scorecard` | (see CLI help) | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb security consent-list` | (see CLI help) | Settings > Environment / policy | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb security consent-set` | (see CLI help) | Settings > Environment / policy | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb serve` | Start localhost API server for UI clients (command parity daemon). | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb sessions list` | List recent chat sessions. | Chat > Toolbar actions / Session list | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb sessions show` | Show one chat session with messages and tool-call summary. | Chat > Toolbar actions / Session list | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb skills list` | Discover local skill packs from skill roots. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb status` | Shortcut for `sb tasks status`. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb tasks approve` | Approve a plan artifact so it can be executed. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb tasks classify` | Classify intent and risk tier for deterministic planning. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb tasks explain` | Explain why each task step is runnable or blocked. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb tasks gate-approve` | Record a human approval decision for a task gate. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb tasks gate-list` | List approval gate decisions for a task graph/session. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb tasks plan` | Plan a deterministic task graph. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb tasks policy` | Preview active policy bundles selected for this task graph's intent/risk scope. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb tasks resume` | Resume from pending/blocked/failed steps without rerunning completed steps. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb tasks run` | Execute a planned task graph via governed action gateway. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb tasks status` | Show task graph execution status and plan artifact lifecycle state. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb tasks templates` | List deterministic task templates and risk-tier constraints. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb templates` | Shortcut for `sb tasks templates`. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb tool-sets` | List available modular tool sets and profile defaults. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb tools` | List chat tool availability under current permission + web modes. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb traces correlation` | Correlate one trace id across decision trace, events, and tool calls. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb traces coverage` | Show trace-id coverage across runtime events and tool calls. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb traces events` | List canonical event-log rows with runtime trace metadata. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb traces gate` | Evaluate release gate recommendation from recent decision traces. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb traces ids` | List available trace ids merged from decision traces, events, and tool calls. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb traces list` | List decision traces. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb traces replay` | Replay a stored trace into an orchestrator-like response envelope. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb traces show` | Show a single decision trace envelope. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb traces tool-calls` | List chat tool-call rows with runtime trace metadata. | Runs & Traces > Run library / timeline | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb travel ask` | Answer travel questions with ranked recommendations and rationale. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb travel book` | Mock-book a travel plan (requires --confirm). | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb travel decisions` | List persisted travel semantic decision records. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb travel goal` | Show goal detail and event history. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb travel goals` | List travel goals. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb travel intents` | List all supported travel intents and metadata. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb travel kg-query` | Query the travel knowledge graph. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb travel kg-seed` | Seed the travel knowledge graph with airports, routes, and hotels. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb travel midway` | Recommend midpoint stopover stays for known road corridors. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb travel monitor` | Check active trips for disruptions. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb travel plan` | Create a travel goal and generate candidate plans. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb travel preferences` | List travel preferences. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb travel recommend` | Show top recommended plan after simulation. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb travel semantic` | Show semantic runtime diagnostics (content/context/composition/consideration). | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb travel simulate` | Run Monte Carlo simulation on candidate plans. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb ui-schema` | Generate and print/export the CLI schema for UI command parity. | Command Runner > Schema command library | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb workflow list` | List scheduled tasks. | Operations > Automations / Health | ⌘K Command Palette (Structured/Raw) | Read-only | No (default) |
| `sb workflow run` | Run a workflow task (supervised). | Operations > Automations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
| `sb workflow schedule` | Schedule a task with optional recurrence. | Operations > Automations / Health | ⌘K Command Palette (Structured/Raw) | Side-effecting | Yes (default policy) |
