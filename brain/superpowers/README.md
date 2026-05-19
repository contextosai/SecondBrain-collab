# brain/superpowers — External CLI Bridges

Thin subprocess wrappers around the `claude` (Claude Code) and `codex` (OpenAI Codex) CLI binaries. Every command automatically fetches relevant vault facts, prior decisions, and open loops from SecondBrain and injects them as grounded context — giving both external tools full domain awareness before they act.

---

## Architecture

```
sb claude run / sb codex run
        │
        ▼
superpowers_cmd.py  (CLI layer)
        │  _build_context(topic)  ←── ContextPackService + bounded evidence retrieval
        │
        ▼
ClaudeBridge / CodexBridge  (brain/superpowers/)
        │  _build_prompt(task, context_preamble)
        │
        ▼
subprocess: claude --print --verbose --output-format stream-json "…"  /  codex exec --sandbox/--full-auto "…"
        │
        ▼
BridgeResult(ok, stdout, stderr, returncode, context_chars, structured_output, events)
```

**Context injection cap:** 12,000 chars (~3 k tokens) — stays well inside the external CLI's context limit while carrying enough grounded knowledge to be useful.

---

## Modules

| File | Class / export | Purpose |
|------|---------------|---------|
| `claude_bridge.py` | `ClaudeBridge` | Wraps `claude --print`; stream-JSON event parsing, init/result runtime metadata capture, structured final-result contract, context injection, workspace flags, model override, timeout, `session_name`+`skills` for durable multi-turn sessions |
| `codex_bridge.py` | `CodexBridge` | Wraps modern `codex exec`; approval-mode sandbox mapping, workspace flags, context injection, JSONL event parsing, structured final-result contract, `session_name`+`skills` — durable sessions pin `CODEX_HOME` into the session workdir so auth + conversation state persist |
| `gemini_bridge.py` | `GeminiBridge` | Wraps `gemini` CLI with the same context-injection + structured-output contract |
| `harness_router.py` | `HarnessRouter`, `REGISTRY`, `PROBE_ONLY_REGISTRY`, `probe_extended()` | Runtime capability registry (`supports_resume`, `supports_skills`, `supports_mcp`, `supports_sandbox`, `bridge_implemented`); covers claude/codex/gemini (first-class) + cursor-agent/opencode/pi/openclaw (probe-only) |
| `sessions.py` | `SessionStore`, `SessionRecord`, `allocate_workdir()` | SQLite-backed `(bridge, name) → (session_id, work_dir, metadata)` — feeds `--resume` and durable workdirs |
| `skill_inject.py` | `inject_skills()`, `provider_skills_dir()` | Writes SKILL.md bundles to each CLI's provider-native path inside the bridge workdir (`.claude/skills/…`, `.codex/skills/…`, etc.) |
| `workspace_context.py` | `load_workspace_context()`, `render_block()` | Standing `<vault>/_workspace_context.md` auto-prepended to every `build_superpowers_context()` output; `SB_WORKSPACE_CONTEXT_PATH` / `SB_WORKSPACE_CONTEXT_DISABLED` env overrides |
| `context.py` | `build_superpowers_context()` | Retrieval-driven vault context preamble (prepends workspace-context block when present) |
| `environment_snapshot.py` | `build_environment_snapshot()` | Read-only coding-worker snapshot with cwd, repo root, git status summary, package managers, validation hints, and key docs |
| `worker_policy.py` / `worker_policy.yaml` | `SuperpowerWorkerPolicy`, `load_worker_policy()` | Bounded policy surface for Claude/Codex worker routing, context budget, approval defaults, review-after-edit, and trace requirements |
| `__init__.py` | `ClaudeBridge`, `CodexBridge`, `BridgeResult` | Package public API |

---

## Governed Worker Runtime

Background sessions can run Claude Code or Codex as durable bridge workers
without changing the public session record contract: records still use
`engine: claude|codex` and `runner_kind: bridge`.

Bridge-backed sessions now pass `session_name=session_id` to the CLI bridge so
external session state is durable per SecondBrain background session. Role
skills from workforce/background metadata are injected through the bridge
`skills` argument. Checkpoints store structured bridge output, event type
summaries, runtime metadata, and environment snapshot metadata in
`engine_payload`.

The default worker policy is:

- Claude for analysis and review.
- Codex for implementation.
- Codex approval mode `suggest` unless an explicit approval-gated flow upgrades
  it.
- Claude permission mode `plan` for governed bridge defaults.
- Environment snapshots enabled before vault context.
- Review-after-edit and structured trace persistence required.

The only autotune-mutable surface for this behavior is
`brain/superpowers/worker_policy.yaml`.

```bash
sb autotune validate superpower_worker
sb autotune bench superpower_worker --pack smoke
sb autotune run superpower_worker --pack smoke
```

The `superpower_worker` lane uses stubbed offline bridge outputs and never calls
live Claude/Codex during default tests.

## CLI Commands (`sb claude` / `sb codex`)

### `sb claude`

| Subcommand | Description |
|-----------|-------------|
| `sb claude run "<task>"` | Run claude with vault context injected |
| `sb claude review <path>` | Review a file or directory with domain knowledge |
| `sb claude check` | Verify `claude` binary is installed and show version |

**Options for `run` and `review`:**

| Flag | Default | Description |
|------|---------|-------------|
| `--context <topic>` | task text | Vault topic for context retrieval |
| `--no-context` | off | Skip vault injection |
| `--model <name>` | none | Pass `--model` to `claude` |
| `--cwd <path>` | current dir | Set Claude working directory |
| `--add-dir <path>` | none | Expose extra directories to Claude (repeatable) |
| `--permission-mode <mode>` | none | Pass `--permission-mode` to `claude` |
| `--top-k <n>` | 8 | Vault chunks to retrieve |
| `--session, -s <name>` | none | Durable session alias — reuses workdir + `--resume`s conversation across turns |
| `--skills a,b,c` | none | Inject SKILL.md bundles into `.claude/skills/…` before invoking |
| `--json` | off | Emit JSON result |

### `sb superpowers sessions`

Manage durable Claude/Codex bridge sessions created with `--session`:

| Subcommand | Description |
|-----------|-------------|
| `sb superpowers sessions list [--bridge claude\|codex] [--json]` | List persisted sessions with workdir + last-used timestamp |
| `sb superpowers sessions show <bridge> <name> [--json]` | Inspect a single session record |
| `sb superpowers sessions reset <bridge> <name>` | Forget the session so next run starts fresh |
| `sb superpowers sessions clear [--bridge NAME] [-y]` | Wipe all sessions (optionally scoped to one bridge) |

### `sb workspace-context`

Manage the standing file (`<vault>/_workspace_context.md`) that SB
auto-prepends to every bridge call:

| Subcommand | Description |
|-----------|-------------|
| `sb workspace-context path` | Print resolved file path |
| `sb workspace-context status` | Summary (enabled, exists, size) |
| `sb workspace-context show [--rendered]` | Show content (or rendered block) |
| `sb workspace-context edit [--editor BIN]` | Open in `$EDITOR` (creates file if missing) |
| `sb workspace-context set "<content>"` | Overwrite |
| `sb workspace-context clear [-y]` | Delete the file |

Env overrides: `SB_WORKSPACE_CONTEXT_PATH`, `SB_WORKSPACE_CONTEXT_DISABLED=1`.

### `sb codex`

| Subcommand | Description |
|-----------|-------------|
| `sb codex run "<task>"` | Run codex with vault context injected |
| `sb codex review <path>` | Review a file or directory with domain knowledge |
| `sb codex check` | Verify `codex` binary is installed and show version |

**Options for `run` and `review`:**

| Flag | Default | Description |
|------|---------|-------------|
| `--context <topic>` | task text | Vault topic for context retrieval |
| `--no-context` | off | Skip vault injection |
| `--approval-mode` | `suggest` | `suggest` \| `auto-edit` \| `full-auto` |
| `--model <name>` | none | Pass `--model` to `codex` |
| `--cwd <path>` | current dir | Set Codex working directory |
| `--add-dir <path>` | none | Expose extra directories to Codex (repeatable) |
| `--top-k <n>` | 8 | Vault chunks to retrieve |
| `--json` | off | Emit JSON result |

**Approval modes:**

| Mode | Native Codex behavior | Safety |
|------|-----------------------|--------|
| `suggest` | `codex exec --sandbox read-only --ask-for-approval never` | Safe — default |
| `auto-edit` | `codex exec --sandbox workspace-write --ask-for-approval never` | Medium |
| `full-auto` | `codex exec --full-auto` | Use with care |

## Structured Runtime Contract

The Claude and Codex bridges are no longer treated as plain text subprocess wrappers.

Claude now runs with:

- `--verbose` because Claude requires it when `--output-format stream-json` is enabled
- `--output-format stream-json` for structured event output
- `--json-schema` for a validated final response contract
- `--include-hook-events` so bridge-visible actions flow back into SecondBrain
- `--no-session-persistence` to keep bridge sessions ephemeral

The Claude bridge also captures runtime metadata from the native event stream,
including session id, model, permission mode, available tools, slash commands,
assistant error codes, and terminal result metadata when present.

Codex now runs with:

- `--json` for JSONL event output
- `--output-schema` for a structured final response
- `--output-last-message` to capture the final machine-readable payload
- `--ephemeral` to avoid persisting bridge session files

Both bridges now target the same structured final payload:

- `status`: `success | partial | blocked | error`
- `summary`: short factual outcome
- `write_status`: `succeeded | denied | no_op | unknown`
- `changed_files`: list of changed workspace-relative paths
- `notes`: additional caveats or blockers
- `next_action`: optional next step

Those fields are surfaced back through `superpower_generate`, `superpower_refactor`,
and `superpower_code_review` so the normal SecondBrain tool-result pipeline can
reason about bridge outcomes without guessing from prose.

---

## Usage Examples

```bash
# Check binaries
sb claude check
sb codex check

# Run with automatic vault context
sb claude run "summarize all open loops"
sb claude run "what decisions were made about the platform module?" --context "platform"

# Review files with SecondBrain domain knowledge
sb claude review brain/agent/agentic.py
sb claude review brain/ --context "agentic runtime architecture"
sb claude run "review the analytics code" --cwd brain --add-dir tests

# Codex — suggest mode (read-only, safe default)
sb codex run "explain the data agent pipeline"

# Codex — apply edits automatically
sb codex run "add unit tests for brain/data_agent/" --approval-mode auto-edit --context "data agent"

# Codex — fully autonomous
sb codex run "refactor to async/await" --approval-mode full-auto
sb codex run "review the planner" --cwd brain --add-dir tests

# Skip vault injection
sb claude run "what is 2+2" --no-context

# JSON output for scripting
sb claude run "list open loops" --json | jq -r '.stdout'
sb codex run "review kernel" --json | jq '.ok'
```

---

## Python API

```python
from brain.superpowers import ClaudeBridge, CodexBridge, BridgeResult

# Build context preamble (normally done by the CLI layer)
context = "# SecondBrain Knowledge\n## open loops\n- Fix auth bug by Friday…"

# Claude
bridge = ClaudeBridge()
if bridge.available():
    result: BridgeResult = bridge.run("summarize open loops", context_preamble=context)
    print(result.stdout)

# Codex
codex = CodexBridge()
if codex.available():
    result = codex.run(
        "add tests for brain/data_agent/",
        context_preamble=context,
        approval_mode="auto-edit",
    )
    print(result.ok, result.returncode)
```

---

## Smoke Test

```bash
# Verify both binaries are available
sb claude check && sb codex check

# Dry-run — no vault needed, --no-context skips retrieval
sb claude run "echo hello from claude" --no-context
sb codex run "print hello world in python" --no-context --approval-mode suggest

# With vault context (requires ingested vault)
sb claude run "what are my open loops?" --top-k 3
sb codex run "explain brain/superpowers/" --context "superpowers bridges"
```

---

## Tests

```bash
.venv/bin/python -m pytest tests/infra/test_superpowers.py -q
# Expected: 43 passed
```

---

## Event Log

Both bridges do not write event log entries directly — they delegate to the external CLI and return a `BridgeResult`. The calling CLI command logs a `superpowers.run` event via `get_event_log()` if wired in future iterations.

---

## Dependencies

No new Python dependencies — uses `subprocess`, `shutil`, and `pathlib` from stdlib. Requires the `claude` and/or `codex` Node.js binaries on `PATH`:

```bash
npm install -g @anthropic-ai/claude-code   # claude
npm install -g @openai/codex               # codex
```

Claude Code also must be authenticated locally before the bridge can run:

```bash
claude --print "hello"   # should not return "Not logged in"
# if it does, complete Claude Code login/setup first
```

When launched via `sb claude`, the Claude bridge strips Anthropic auth environment variables such as `ANTHROPIC_API_KEY` before spawning the subprocess. SecondBrain still loads those keys for its own hosted-provider runtime, but passing them through to Claude Code can force Claude onto API-key auth instead of the user's local Claude session and produce billing failures even when raw `claude --print` works. Set `SB_CLAUDE_PRESERVE_AUTH_ENV=1` only if you explicitly want `sb claude` to inherit those auth vars.

Likewise, `sb codex` strips OpenAI auth environment variables such as `OPENAI_API_KEY` before spawning the Codex subprocess so it can use the same local Codex login/session path as raw `codex ...`. Set `SB_CODEX_PRESERVE_AUTH_ENV=1` only if you explicitly want the bridge to inherit those auth vars.
