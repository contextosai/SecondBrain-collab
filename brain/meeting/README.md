# brain/meeting — MeetingCopilotAgent

A kernel-native meeting intelligence agent.  It uses an LLM (via the
`brain/providers/` abstraction) to call five read-only tools and synthesise
a structured `MeetingOutput`.  When no API key is configured, or when the LLM
call fails, the agent silently falls back to the deterministic regex/keyword
pipeline so offline use is always possible.

---

## Quick start

```python
from brain.meeting import run_meeting_copilot

output = run_meeting_copilot(
    transcript="Alice: I will fix the auth bug by Friday.\nBob: I'll deploy by Monday.",
    title="Sprint Sync",
    participants=["Alice", "Bob"],
)

print(output.summary)
for item in output.action_items:
    print(f"[{item.priority.value}] {item.owner}: {item.description}")
```

## CLI

```bash
# Deterministic path (no API key needed)
sb meeting extract --text "Alice: I'll fix the login bug by Friday." --title "Sprint Sync"

# LLM-directed — uses ANTHROPIC_API_KEY from environment (or .env)
source /opt/SecondBrain/.env
sb meeting extract --text "Alice: I'll fix the login bug by Friday." --provider anthropic

# Specific model override
sb meeting extract --text "..." --provider anthropic --model claude-3-5-haiku-latest

# From a file
sb meeting extract path/to/transcript.txt

# JSON output for scripting
sb meeting extract --text "Bob: Deploy to prod by Monday." --json
```

---

## Architecture

```
MeetingCopilotAgent.run()
  ├─ _run_with_llm()                    ← LLM path (when provider available)
  │    ├─ provider.generate(…, tools=MEETING_TOOL_SCHEMAS)
  │    │    LLM calls extract_actions / detect_owners / extract_risks /
  │    │         detect_follow_ups / summarize_meeting (max 8 turns)
  │    ├─ ToolExecutor.execute() for each tool call
  │    └─ synthesis turn → JSON → MeetingOutput
  └─ _run_deterministic()               ← fallback (regex/keyword rules)
       detect_owners → extract_actions → extract_risks →
       detect_follow_ups → summarize

RunContext (SafetyMode.SAFE — read-only tools only)
MemoryBundle
  ├── working  — scratch space during run
  ├── episodic — trace-scoped intermediate results
  └── durable  — persists high-priority action items + owner commitments
```

### Strict LLM mode

When the CLI `--provider` flag is set, `strict_llm=True` is passed to
`run_meeting_copilot`.  In this mode any LLM failure surfaces as an error
instead of falling back to the rule-based path, so the user gets a clear
message (e.g. missing API key) rather than silent degradation.

---

## Package layout

```
brain/meeting/
├── __init__.py     # re-exports MeetingCopilotAgent, run_meeting_copilot,
│                   # MeetingInput, MeetingOutput
├── models.py       # MeetingInput, ActionItem, MeetingRisk,
│                   # MeetingFollowUp, MeetingOutput
├── tools.py        # 5 deterministic tools + TOOL_SPECS + TOOL_CALLABLES
│                   # + MEETING_TOOL_SCHEMAS + TOOL_SCHEMA_NAME_MAP
├── prompts.py      # SYSTEM_PROMPT for the LLM path
├── agent.py        # MeetingCopilotAgent, run_meeting_copilot
└── README.md       # this file
```

---

## Tools

All five tools are `SafetyClass.READ_ONLY` and `idempotent=True`.

| Kernel tool ID              | LLM schema name    | What it does                                   |
|-----------------------------|--------------------|------------------------------------------------|
| `meeting.extract_actions`   | `extract_actions`  | Pull action items (owner + deadline) from text |
| `meeting.detect_owners`     | `detect_owners`    | List unique participant names                  |
| `meeting.extract_risks`     | `extract_risks`    | Identify risk keywords (blocker, escalate, …)  |
| `meeting.detect_follow_ups` | `detect_follow_ups`| Find follow-up items (review, schedule, …)     |
| `meeting.summarize`         | `summarize_meeting`| Produce a one-paragraph meeting summary        |

> **Note:** Provider APIs (Anthropic, OpenAI) reject tool names containing dots.
> `MEETING_TOOL_SCHEMAS` uses dot-free names; `TOOL_SCHEMA_NAME_MAP` translates
> them back to kernel IDs for `ToolExecutor.execute()`.

---

## Decision records

The agent emits two `RuntimeDecisionRecord` entries per run:

| Key                       | `rationale.method`          |
|---------------------------|-----------------------------|
| `support.meeting.extract` | `"llm-directed"` or `"rule-based"` |
| `support.meeting.followup`| same                        |

---

## Tests

```bash
make test-meeting
# or
.venv/bin/python -m pytest tests/test_meeting_copilot.py -q
```

44 unit + integration tests cover:

- All 5 tools (empty + populated transcripts)
- LLM path with `_MockProvider` (tool-call loop + synthesis)
- Fallback to deterministic on provider error
- `MEETING_TOOL_SCHEMAS` structure (no dots in names, map coverage)
- Agent E2E run + decision record emission + memory integration
- namespace coverage (`support.meeting.*` keys registered)
