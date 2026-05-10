# Add New Agents: Step-by-Step Guide

This guide is the practical playbook for adding new agents in SecondBrain.

## Choose a path

| Path | Pattern | Use when |
|------|---------|----------|
| **A** | Chat agent profile | You want a new persona/tool-set combination for `sb chat` |
| **B** | Meeting-to-Decisions workflow role | You want to add a step inside the existing multi-agent meeting pipeline |
| **C** | Kernel-native deterministic agent | You need a reliable, fully deterministic agent with audited tool execution and decision records |
| **D** | LLM-directed kernel agent | Like C, but tools are called by the LLM (tool-calling loop) with a deterministic fallback |
| **E** | Multi-sub-agent deterministic pipeline | You need a sequential chain of specialist sub-agents (each with typed contracts and decision records) |
| **F** | AgenticRuntime goal handler | You want the Planner→Executor→Critic loop: planning, execution, critique, and bounded repair |

**Quick decision tree:**

```
Is it a reusable chat persona?          → Path A
Does it slot into the meeting pipeline? → Path B
Do you need guaranteed reproducibility with no LLM calls?
  ├─ Single agent (≤ 5 tools)?          → Path C
  └─ Multi-stage pipeline (5+ steps)?   → Path E
Do you want LLM-directed tool calling with a deterministic safety net?
                                         → Path D
Do you want autonomous planning + critique over a goal?
                                         → Path F
```

## Prerequisites

1. Run from repo root: `/opt/SecondBrain`.
2. Ensure dependencies are installed and tests run.
3. Decide agent scope up front:
   - Role objective
   - Allowed tools/capabilities
   - Output contract
   - Prompt ownership (default vs team override)

## Path A: Add a New Chat Agent Profile

### Step 1) Define the profile in config

Add a profile in `~/.config/secondbrain/config.yaml`:

```yaml
agents:
  profiles:
    code_reviewer:
      description: "Security and quality-focused reviewer"
      think_level: high
      web_mode: auto
      top_k: 8
      max_steps: 10
      timeout_s: 180
      lane: research
      tool_sets: ["code", "git", "testing", "research"]
```

If you need a built-in default for all users, also update `AgentSettings.profiles` in `brain/config.py`.

### Step 2) Add prompt text in the prompt store

Create a team-owned prompt file.

Prompt id convention for custom profiles:

- `agent.profile.<profile_name>`

Example:

`vault/_prompts/teams/agent/code_reviewer.prompt.yaml`

```yaml
prompt_id: agent.profile.code_reviewer
version: "1.0.0"
text: |-
  You are SecondBrain's code reviewer agent.
  - Prioritize correctness, regressions, and security risks.
  - Return concrete findings first, then recommendations.
  - Require evidence from code and tests for claims.
```

If this profile is globally shipped as a built-in, also add the prompt id to:

- `brain/prompts/defaults.py`
  - `AGENT_PROFILE_PROMPT_IDS`
  - `DEFAULT_PROMPTS`

### Step 3) Ensure tool sets are valid

Check each `tool_sets` value exists in `AgentToolRegistry.AVAILABLE_TOOL_SETS` (`brain/agent/tools.py`).

### Step 4) Validate profile discovery

```bash
sb agents list
sb chat --agent-profile code_reviewer
```

In-chat checks:

```text
/agent code_reviewer
/status
```

### Step 5) Verify prompt resolution source

```bash
sb chat prompt --agent-profile code_reviewer
```

Confirm prompt id/version/source are what you expect.

### Step 6) Add tests

Minimum test updates:

1. Profile resolution test in `tests/test_agent_profiles.py`.
2. Prompt behavior test in `tests/test_prompts.py`.

### Step 7) Run quality gates

```bash
ruff check brain tests
uv run pytest tests/test_agent_profiles.py tests/test_prompts.py
```

## Path B: Add a New Role to Meeting-to-Decisions Multi-Agent Workflow

Current roles:

1. `extractor`
2. `verifier`
3. `planner`
4. `notifier`

Add a fifth role (example: `risk_reviewer`) using both local and ADK paths.

### Step 1) Add local role agent

Update `brain/decisions/meeting_agents.py`:

1. Create `RiskReviewerAgent` with:
   - `agent_id`
   - `decision_key`
   - `run(...) -> tuple[domain_output, AgentReport]`
2. Insert it into `MeetingAgentOrchestrator.run(...)` in the right order.
3. Pass its output to downstream roles.

### Step 2) Register decision namespace key

Add key in `brain/decisions/namespace.py`:

- `myra.meeting.risk_reviewer`

### Step 3) Add ADK schema + prompt mapping

Update `brain/decisions/meeting_adk.py`:

1. Add output model for role output.
2. Add ADK `LlmAgent` node with `output_schema` and `output_key`.
3. Include role output in final `AgenticMeetingResult`.
4. Emit prompt metadata in `AgentReport.metadata`.

### Step 4) Add default prompt id and text

Update `brain/prompts/defaults.py`:

1. Add id to `MEETING_ADK_PROMPT_IDS`.
2. Add `PromptDefinition` entry in `DEFAULT_PROMPTS`.

### Step 5) Add team override prompt file

Create:

`vault/_prompts/teams/meeting/risk_reviewer.prompt.yaml`

```yaml
prompt_id: meeting.adk.risk_reviewer.instruction
version: "1.0.0"
text: |-
  Use prior outputs to identify unresolved launch and compliance risks.
  Keep only actionable, evidence-backed risks.
```

### Step 6) Wire workflow and CLI/chat behavior

Update `brain/decisions/meeting_workflow.py` to ensure:

1. Role output is included in final artifacts if needed.
2. Runtime records include role metadata.
3. Step table reports role completion.

Then verify CLI/chat command paths still work:

- `brain/cli/decisions.py`
- `brain/chat/commands/meeting_flow.py`

### Step 7) Add tests

Minimum:

1. `tests/test_meeting_agents.py` for local role order and output.
2. `tests/test_meeting_adk.py` for prompt resolution or ADK guardrails.
3. `tests/test_meeting_decisions_cli.py` for workflow path.
4. `tests/test_chat_meeting_flow.py` for chat command path.

### Step 8) Validate end-to-end

```bash
sb decisions meeting ./notes/sprint-sync.md --engine local
sb decisions meeting ./notes/sprint-sync.md --engine adk --adk-model gemini-2.5-flash
```

Chat path:

```text
/meeting-flow ./notes/sprint-sync.md --engine auto --yes
```

## Path C: Add a Kernel-Native Agent

Use this path when you need a **deterministic, auditable agent** with no LLM
dependency — one that enforces tool safety, records decisions, and persists
memory across runs.  `MeetingCopilotAgent` (`brain/meeting/agent.py`) is the
canonical example.

### Step 1) Define models

Create `brain/<domain>/models.py` with Pydantic models for input and output:

```python
from pydantic import BaseModel, Field

class MyInput(BaseModel):
    text: str
    title: str = ""

class MyOutput(BaseModel):
    trace_id: str
    results: list[str]
    summary: str
    metadata: dict = Field(default_factory=dict)
```

### Step 2) Register decision namespace keys

Add your namespace to `brain/decisions/namespace.py`:

```python
DECISION_NAMESPACES: dict[str, list[str]] = {
    ...
    "my_domain": [
        "my_domain.run.completed",
        "my_domain.result.key_decision",
    ],
}
```

Keys must be in `a.b.c` dotted format (three or more parts).

### Step 3) Implement deterministic tools

Create `brain/<domain>/tools.py`.  Each tool must be a plain callable that
accepts `dict → ToolResult` and returns `ToolResult.ok(...)` or
`ToolResult.error(...)`.

```python
from brain.kernel import ToolSpec, ToolResult, SafetyClass

MY_SPEC = ToolSpec(
    tool_id="my_domain.extract",
    name="My Extractor",
    description="...",
    safety_class=SafetyClass.READ_ONLY,
    idempotent=True,
    max_retries=2,
)

def _extract(args: dict) -> ToolResult:
    text = args.get("text", "")
    items = [line for line in text.splitlines() if line.strip()]
    return ToolResult.ok("my_domain.extract", {"items": items})

TOOL_SPECS = [MY_SPEC]
TOOL_CALLABLES = {"my_domain.extract": _extract}
```

### Step 4) Write the agent class

Create `brain/<domain>/agent.py`:

```python
from brain.kernel import RunContext, SafetyMode, MemoryBundle
from brain.kernel.tooling.registry import ToolRegistry
from brain.kernel.tooling.executor import ToolExecutor
from brain.kernel.tooling.permissions import ToolPolicy
from brain.decisions.record import RuntimeDecisionRecord, DecisionStatus
from brain.decisions.store import RuntimeDecisionStore
from .models import MyInput, MyOutput
from .tools import TOOL_SPECS, TOOL_CALLABLES

class MyAgent:
    def __init__(self, decision_store: RuntimeDecisionStore | None = None):
        self._decision_store = decision_store
        self._registry = ToolRegistry()
        for spec in TOOL_SPECS:
            self._registry.register(spec, TOOL_CALLABLES[spec.tool_id])

    def run(self, inp: MyInput) -> MyOutput:
        ctx = RunContext.create(agent_name="my_agent", safety_mode=SafetyMode.SAFE)
        memory = MemoryBundle.create(trace_id=ctx.trace_id)
        executor = ToolExecutor(
            registry=self._registry,
            policy=ToolPolicy.safe_mode(),
        )

        result = executor.execute(ctx, "my_domain.extract", {"text": inp.text})

        dr = RuntimeDecisionRecord(
            decision_key="my_domain.run.completed",
            status=DecisionStatus.DECIDED,
            output={"items_found": len(result.data.get("items", []))},
            lineage={"run_id": ctx.run_id, "trace_id": ctx.trace_id},
        )
        if self._decision_store is not None:
            try:
                self._decision_store.emit(dr)
            except Exception:
                pass

        memory.durable.put(f"last_run_{ctx.run_id}", result.data, ttl_s=3600.0)

        return MyOutput(
            trace_id=ctx.trace_id,
            results=result.data.get("items", []),
            summary=f"Processed {len(result.data.get('items', []))} items",
            metadata={"run_id": ctx.run_id},
        )


def run_my_agent(text: str, *, title: str = "") -> MyOutput:
    return MyAgent().run(MyInput(text=text, title=title))
```

### Step 5) Add a CLI command

Create `brain/cli/<domain>_cmd.py` (follow the pattern in
`brain/cli/meeting_cmd.py`) and register it in `brain/cli/__init__.py`:

```python
from brain.cli import my_domain_cmd as _my_domain_cmd
# ...
_my_domain_cmd.register(app)
```

### Step 6) Add tests

Minimum coverage:

```
tests/test_<domain>_agent.py   — tool unit tests + agent E2E + memory + decisions
tests/test_<domain>_cli.py     — CLI smoke tests via typer.testing.CliRunner
```

Run with:

```bash
.venv/bin/python -m pytest tests/test_<domain>_agent.py tests/test_<domain>_cli.py -q
```

### Step 7) Validate end-to-end

```bash
sb <domain> <command> --text "Sample input."
sb <domain> <command> --text "Sample input." --json
sb decisions list --namespace my_domain
sb kernel namespaces  # confirm new namespace appears
```

### Path C Definition of Done

1. Models, tools, agent, and CLI are implemented and tested.
2. Decision namespace keys are registered and emitted.
3. `sb kernel namespaces --json` shows your new namespace.
4. All tests pass under `make test` (or `uv run pytest`).
5. `brain/<domain>/README.md` documents quick-start and tool table.

---

## Path D: LLM-Directed Kernel Agent (with Deterministic Fallback)

Use this path when you want the LLM to choose which tools to call and in what
order, while guaranteeing the agent still works without an API key.
`MeetingCopilotAgent` v1.1 (`brain/meeting/agent.py`) is the canonical
example.

### Step 1) Complete Path C steps 1–3

Follow Path C to define models, register decision namespace keys, and
implement deterministic tools. Every LLM-directed tool must also have a
`ToolSpec` and a working deterministic implementation — the fallback uses these
directly.

### Step 2) Add JSON-schema tool definitions for the LLM

Add an `TOOL_SCHEMAS` list alongside your `TOOL_SPECS`. Provider APIs (Anthropic,
OpenAI) reject tool names with dots, so use underscore names and maintain a
mapping back to kernel IDs:

```python
# brain/<domain>/tools.py

TOOL_SCHEMAS = [
    {
        "name": "extract_results",          # no dots — provider-safe
        "description": "Extract results from input text.",
        "input_schema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Source text"},
            },
            "required": ["text"],
        },
    },
]

# Map schema name → kernel tool_id for ToolExecutor.execute()
TOOL_SCHEMA_NAME_MAP: dict[str, str] = {
    "extract_results": "my_domain.extract",
}
```

### Step 3) Write a system prompt

Create `brain/<domain>/prompts.py`:

```python
SYSTEM_PROMPT = """\
You are an assistant specialised in <domain>.

Available tools: extract_results.
Call tools to gather data, then produce a JSON object that matches this schema:
{"results": [...], "summary": "..."}

Rules:
- Call tools before producing the final JSON.
- Never invent data not present in the input.
- If a tool returns an error, note it in the summary.
"""
```

### Step 4) Implement the LLM path in the agent class

Structure the agent with `_run_with_llm` (primary) and `_run_deterministic`
(fallback). Use the same `ToolExecutor` for both:

```python
import json
from brain.kernel import RunContext, SafetyMode, MemoryBundle, ToolResult
from brain.kernel.tooling.registry import ToolRegistry
from brain.kernel.tooling.executor import ToolExecutor
from brain.kernel.tooling.permissions import ToolPolicy
from brain.decisions.record import RuntimeDecisionRecord, DecisionStatus
from brain.decisions.store import RuntimeDecisionStore
from brain.providers.base import LLMProvider
from brain.providers import make_provider_chain
from .models import MyInput, MyOutput
from .tools import TOOL_SPECS, TOOL_CALLABLES, TOOL_SCHEMAS, TOOL_SCHEMA_NAME_MAP
from .prompts import SYSTEM_PROMPT

MAX_TOOL_TURNS = 8

class MyAgent:
    def __init__(
        self,
        provider: LLMProvider | None = None,
        decision_store: RuntimeDecisionStore | None = None,
    ):
        self._provider = provider  # None → lazy chain on first use
        self._decision_store = decision_store
        self._registry = ToolRegistry()
        for spec in TOOL_SPECS:
            self._registry.register(spec, TOOL_CALLABLES[spec.tool_id])
        self._executor = ToolExecutor(
            registry=self._registry,
            policy=ToolPolicy.safe_mode(),
        )

    def run(self, inp: MyInput) -> MyOutput:
        ctx = RunContext.create(agent_name="my_agent", safety_mode=SafetyMode.SAFE)
        method = "llm-directed"
        try:
            output = self._run_with_llm(inp, ctx)
        except Exception:
            method = "rule-based"
            output = self._run_deterministic(inp, ctx)

        dr = RuntimeDecisionRecord(
            decision_key="my_domain.run.completed",
            status=DecisionStatus.DECIDED,
            output={"method": method, "result_count": len(output.results)},
            lineage={"run_id": ctx.run_id, "trace_id": ctx.trace_id},
        )
        if self._decision_store is not None:
            try:
                self._decision_store.emit(dr)
            except Exception:
                pass
        return output

    def _run_with_llm(self, inp: MyInput, ctx) -> MyOutput:
        provider = self._provider or make_provider_chain(["anthropic", "openai"])
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": inp.text},
        ]
        for _ in range(MAX_TOOL_TURNS):
            result = provider.generate(messages, TOOL_SCHEMAS, tool_choice="auto")
            if not result.tool_calls:
                data = json.loads(result.text)
                return MyOutput(
                    trace_id=ctx.trace_id,
                    results=data.get("results", []),
                    summary=data.get("summary", ""),
                )
            for tc in result.tool_calls:
                kernel_id = TOOL_SCHEMA_NAME_MAP[tc.name]
                tr: ToolResult = self._executor.execute(ctx, kernel_id, tc.arguments)
                messages.append({"role": "tool", "content": str(tr.data)})
        raise RuntimeError("max tool turns reached without final response")

    def _run_deterministic(self, inp: MyInput, ctx) -> MyOutput:
        tr = self._executor.execute(ctx, "my_domain.extract", {"text": inp.text})
        items = tr.data.get("items", [])
        return MyOutput(
            trace_id=ctx.trace_id,
            results=items,
            summary=f"Extracted {len(items)} items (rule-based).",
        )
```

### Step 5) Add CLI command, tests, and validate

Same as Path C Steps 5–7. Also add:

- An LLM path test using a `_MockProvider` that emits canned tool-call + synthesis turns.
- A fallback test that injects a failing provider and confirms `method == "rule-based"`.
- A test that `TOOL_SCHEMA_NAME_MAP` has a key for every entry in `TOOL_SCHEMAS`.

```bash
sb <domain> <command> --text "Sample."
sb <domain> <command> --text "Sample." --provider anthropic
sb decisions list --namespace my_domain
```

### Path D Definition of Done

All Path C items, plus:

1. `TOOL_SCHEMAS` and `TOOL_SCHEMA_NAME_MAP` are consistent with `TOOL_SPECS`.
2. LLM path test covers: tool-call turns + synthesis + fallback trigger.
3. `strict_llm=True` mode surfaces LLM errors clearly (no silent fallback).
4. `brain/<domain>/prompts.py` is documented with expected output schema.

---

## Path E: Multi-Sub-Agent Deterministic Pipeline

Use this path when the task naturally decomposes into specialist stages, each
with its own typed contract and decision record, running sequentially with no
LLM calls. `MarketingAgent` (`brain/marketing/`) is the canonical example.

### Step 1) Map the pipeline stages

Enumerate every stage with: name, input type, output type, and decision key.

| Stage | Input | Output | Decision key |
|-------|-------|--------|-------------|
| Extractor | `MyInput` | `ExtractedSpec` | `my_domain.extraction` |
| Validator | `ExtractedSpec` | `ValidatedSpec` | `my_domain.validation` |
| Planner | `ValidatedSpec` | `ExecutionPlan` | `my_domain.planning` |
| Evaluator | `ExecutionPlan` | `EvaluationReport` | `my_domain.evaluation` |

### Step 2) Define per-stage contracts

Create `brain/<domain>/contracts.py`:

```python
from pydantic import BaseModel, Field

class ExtractedSpec(BaseModel):
    intent: str
    needs_clarification: list[str] = Field(default_factory=list)
    confidence: float = 0.0

class ValidatedSpec(BaseModel):
    ok: bool
    issues: list[str] = Field(default_factory=list)
    spec: ExtractedSpec

class ExecutionPlan(BaseModel):
    steps: list[str]
    dry_run: bool = True

class EvaluationReport(BaseModel):
    passed: bool
    risk_score: float
    notes: list[str] = Field(default_factory=list)

class MyRunResult(BaseModel):
    trace_id: str
    spec: ValidatedSpec
    plan: ExecutionPlan
    report: EvaluationReport

    def to_summary(self) -> dict:
        return {
            "passed": self.report.passed,
            "risk": self.report.risk_score,
            "steps": self.plan.steps,
        }
```

### Step 3) Implement each sub-agent

Create individual files under `brain/<domain>/agents/`:

```python
# brain/<domain>/agents/extractor.py
from brain.kernel import RunContext, ToolResult
from brain.kernel.tooling.executor import ToolExecutor
from ..contracts import ExtractedSpec

class ExtractorAgent:
    agent_id = "agent.my_domain.extractor"

    def run(self, text: str, executor: ToolExecutor, ctx: RunContext) -> ExtractedSpec:
        tr: ToolResult = executor.execute(ctx, "my_domain.extract", {"text": text})
        return ExtractedSpec(
            intent=tr.data.get("intent", "unknown"),
            confidence=float(tr.data.get("confidence", 0.0)),
        )
```

### Step 4) Write the orchestrator

Create `brain/<domain>/orchestrator.py`:

```python
from brain.kernel import RunContext, SafetyMode
from brain.kernel.tooling.executor import ToolExecutor
from brain.kernel.tooling.registry import ToolRegistry
from brain.kernel.tooling.permissions import ToolPolicy
from brain.decisions.record import RuntimeDecisionRecord, DecisionStatus
from brain.decisions.store import RuntimeDecisionStore
from .contracts import MyRunResult
from .agents.extractor import ExtractorAgent
from .agents.validator import ValidatorAgent
from .agents.planner import PlannerAgent
from .agents.evaluator import EvaluatorAgent
from .tools import TOOL_SPECS, TOOL_CALLABLES

def _emit(store: RuntimeDecisionStore | None, key: str, output: dict, ctx: RunContext) -> None:
    """Emit a decision record, swallowing errors if store is unavailable."""
    dr = RuntimeDecisionRecord(
        decision_key=key,
        status=DecisionStatus.DECIDED,
        output=output,
        lineage={"run_id": ctx.run_id, "trace_id": ctx.trace_id},
    )
    if store is not None:
        try:
            store.emit(dr)
        except Exception:
            pass


class MyOrchestrator:
    def __init__(self, decision_store: RuntimeDecisionStore | None = None):
        self._decision_store = decision_store

    def run(self, text: str) -> MyRunResult:
        ctx = RunContext.create(agent_name="my_domain.orchestrator", safety_mode=SafetyMode.SAFE)
        registry = ToolRegistry()
        for spec in TOOL_SPECS:
            registry.register(spec, TOOL_CALLABLES[spec.tool_id])
        executor = ToolExecutor(registry=registry, policy=ToolPolicy.safe_mode())

        spec = ExtractorAgent().run(text, executor, ctx)
        _emit(self._decision_store, "my_domain.extraction", {"intent": spec.intent}, ctx)

        validated = ValidatorAgent().run(spec, executor, ctx)
        _emit(self._decision_store, "my_domain.validation", {"ok": validated.ok}, ctx)

        plan = PlannerAgent().run(validated, executor, ctx)
        _emit(self._decision_store, "my_domain.planning", {"steps": len(plan.steps)}, ctx)

        report = EvaluatorAgent().run(plan, executor, ctx)
        _emit(self._decision_store, "my_domain.evaluation", {"passed": report.passed}, ctx)

        return MyRunResult(
            trace_id=ctx.trace_id,
            spec=validated,
            plan=plan,
            report=report,
        )
```

### Step 5) Register namespaces, add CLI, tests, validate

Same as Path C Steps 2, 5–7. Also add:

- One unit test per sub-agent with a stub `ToolExecutor`.
- An E2E test calling `MyOrchestrator().run(...)` and asserting `result.report.passed`.
- A decision record test confirming all 4 keys are emitted.

### Path E Definition of Done

1. Each sub-agent has a typed input and output contract.
2. No LLM calls anywhere in the pipeline — reproducible with a fixed seed.
3. Every stage emits a `RuntimeDecisionRecord`.
4. `sb decisions list --namespace my_domain` shows all stage keys.
5. `MyRunResult.to_summary()` returns a dict safe for `--json` output.
6. Tests run in `< 1 s` without network access.

---

## Path F: AgenticRuntime Goal Handler

Use this path when you want autonomous, multi-step goal execution with a
Planner→Executor→Critic loop, bounded repair, and OTEL tracing.  The
`AgenticRuntime` in `brain/agent/agentic.py` handles the loop mechanics; you
only need to register tools and wire the CLI.

> **Note:** `AgenticRuntime` (`brain/agent/agentic.py`) is the autonomous
> goal handler used for `/plan` + `/run` in `sb chat`.  It is completely
> separate from `AgentRunner` (`brain/agent_runtime/runner.py`), which
> manages persistent gateway sessions for `sb chat` itself.  Do not mix
> these two classes.

### Step 1) Register tools in the kernel registry

Tools used by the agentic loop must be registered in `ToolRegistry` and have
valid `ToolSpec` entries (see Path C Step 3).  The `AgenticRuntime` calls
`ToolExecutor.execute(ctx, step.tool_id, step.args)` for each `PlanStep`.

```python
from brain.kernel.tooling.registry import ToolRegistry
from brain.kernel import ToolSpec, SafetyClass

registry = ToolRegistry()
registry.register(MY_SPEC, my_callable)
```

### Step 2) Configure the ModelRouter (optional)

By default `AgenticRuntime` uses the global `ModelRouter` from config:

```toml
# ~/.config/secondbrain/config.toml
[model_router]
fast_providers = ["anthropic", "openai"]
fast_model     = "claude-haiku-4-5-20251001"
deep_providers = ["anthropic", "openai"]
deep_model     = "claude-sonnet-4-6"
```

The runtime reads this automatically; no per-call override is needed unless
you are running tests with a mock provider.

### Step 3) Run the loop

```python
from brain.agent.agentic import AgenticRuntime
from brain.kernel import RunContext, SafetyMode

runtime = AgenticRuntime(tool_registry=registry)
ctx = RunContext.create(agent_name="my_agentic_agent", safety_mode=SafetyMode.SAFE)
# Pass dry_run via ctx.metadata — NOT a constructor argument
ctx.metadata["dry_run"] = True   # omit or set False for live tool calls
record = runtime.run("Summarise all open loops in vault/", ctx)

print(record.final_answer)
print(f"Passed: {record.critique.passed}")
print(f"Iterations: {record.iterations}")
```

`AgenticRunRecord` fields:

| Field | Type | Meaning |
|-------|------|---------|
| `run_id` | `str` | Unique ID for this run |
| `goal` | `str` | Input goal |
| `plan` | `Plan` | LLM-generated plan |
| `artifacts` | `list[StepArtifact]` | Per-step tool results |
| `critique` | `Critique` | Critic's pass/fail + repair steps |
| `final_answer` | `str` | Synthesised answer |
| `episode_summary` | `str` | One-line summary of the run |
| `iterations` | `int` | Number of plan-execute-critique cycles |
| `dry_run` | `bool` | Whether tool calls were skipped |
| `total_tokens` | `int` | Estimated tokens used (always 0 in current impl) |
| `wall_ms` | `int` | Wall-clock time |

### Step 4) Add CLI command

```python
# brain/cli/my_agentic_cmd.py
import json as _json
import typer
from brain.agent.agentic import AgenticRuntime
from brain.kernel import RunContext, SafetyMode
from brain.kernel.tooling.registry import ToolRegistry
from .tools import MY_SPEC, my_callable

app = typer.Typer(name="my-agent")

@app.command()
def run(goal: str, dry_run: bool = False, json_out: bool = typer.Option(False, "--json")):
    registry = ToolRegistry()
    registry.register(MY_SPEC, my_callable)
    runtime = AgenticRuntime(tool_registry=registry)
    ctx = RunContext.create(agent_name="my_agentic_agent", safety_mode=SafetyMode.SAFE)
    if dry_run:
        ctx.metadata["dry_run"] = True
    record = runtime.run(goal, ctx)
    if json_out:
        typer.echo(_json.dumps(record.model_dump(), default=str))
    else:
        typer.echo(record.final_answer)
        typer.echo(f"Critique passed: {record.critique.passed}")
        typer.echo(f"Iterations: {record.iterations}")

def register(parent: typer.Typer) -> None:
    parent.add_typer(app, name="my-agent")
```

### Step 5) Add tests

```python
# tests/test_my_agentic_agent.py

def test_run_dry_run():
    registry = ToolRegistry()
    registry.register(MY_SPEC, my_callable)
    runtime = AgenticRuntime(tool_registry=registry)
    ctx = RunContext.create(agent_name="my_agentic_agent", safety_mode=SafetyMode.SAFE)
    ctx.metadata["dry_run"] = True  # dry_run is NOT a constructor arg
    record = runtime.run("Do something", ctx)
    assert record.dry_run is True
    assert record.plan.steps  # planner produced steps

def test_run_with_mock_provider():
    # Inject a MockProvider that returns a canned Plan JSON, then a Critique JSON
    ...
```

### Step 6) Validate

```bash
sb my-agent run "Summarise open loops in vault/" --dry-run
sb my-agent run "Summarise open loops in vault/"
sb traces correlation --session-id <id> --json   # shows agentic.run span
```

### Path F Definition of Done

1. Tools are registered with valid `ToolSpec` entries (safety class, retries).
2. `AgenticRunRecord` is returned and contains a non-empty `final_answer`.
3. OTEL span `agentic.run` appears in `sb traces correlation`.
4. Dry-run mode is enabled via `ctx.metadata["dry_run"] = True` and skips `ToolExecutor` calls.
5. At least one test uses a `MockProvider` to avoid real LLM calls in CI.

---

## Prompt Store Conventions (Recommended)

Use team-wise files under `vault/_prompts/teams`:

1. `teams/agent/*.prompt.yaml` for chat profile prompts.
2. `teams/meeting/*.prompt.yaml` for meeting workflow ADK role prompts.

Conventions:

1. One prompt per file.
2. Use semantic versions (`1.0.0`, `1.1.0`).
3. Keep placeholder variables unchanged when required (example: `{extractor_output}`).
4. Do not duplicate the same `prompt_id` across files unless intentional.

## Definition of Done

An agent addition is complete when:

1. Profile/role is discoverable through CLI/chat (Path A/B) or via `sb <domain>` (Paths C–F).
2. Prompt resolves from expected source (`default` or override), where applicable.
3. Decision keys and runtime metadata are emitted correctly (verify with `sb decisions list`).
4. Tests pass under `make test` with no network calls in CI.
5. `brain/<domain>/README.md` (or `docs/<domain>.md`) documents quick-start, tool table, and smoke-test command.
6. Path-specific acceptance criteria are satisfied (see each path's "Definition of Done").
