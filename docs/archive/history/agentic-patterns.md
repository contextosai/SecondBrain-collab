# Agentic AI Patterns Reference

> Patterns extracted from OpenClaw and other production agentic systems.
> Use this as a reference when enhancing SecondBrain's agent capabilities.

---

## 1. Agent Runtime Architectures

### 1.1 Embedded Agent Runtime
Run the agent in-process rather than via external API calls. Benefits:
- **Lower latency**: No HTTP round-trips for each turn
- **Streaming callbacks**: Emit events as they occur
- **Better resource control**: Memory, CPU, timeout management

```
┌─────────────────────────────────────┐
│           Agent Runtime             │
│  ┌───────────┐  ┌───────────────┐   │
│  │  LLM Call │→ │ Tool Executor │   │
│  └───────────┘  └───────────────┘   │
│        ↓              ↓             │
│  ┌───────────────────────────────┐  │
│  │     Streaming Callbacks       │  │
│  │  onPartial | onTool | onFinal │  │
│  └───────────────────────────────┘  │
└─────────────────────────────────────┘
```

### 1.2 Attempt-Based Execution
Each agent run is an "attempt" that:
1. Loads session history (JSONL format)
2. Builds system prompt with context
3. Executes tool-calling loop
4. Handles errors with retry/failover
5. Persists results to session file

**Pattern**: Treat each conversation turn as an isolated attempt with explicit state loading and saving.

---

## 2. Multi-Agent Coordination

### 2.1 Sub-Agent Spawning
Spawn isolated agents for parallel/background work:

```
Main Agent
    │
    ├─spawn→ SubAgent A (task: "research X")
    │            └─ runs in isolated session
    │            └─ announces result back
    │
    └─spawn→ SubAgent B (task: "search Y")
                 └─ runs concurrently
                 └─ announces result back
```

**Key Properties**:
- **Isolated sessions**: Don't inherit parent tools
- **Auto-cleanup**: Archive after configurable delay
- **Result announcement**: Report back to originating channel

### 2.2 Lane-Based Concurrency Control
Prevent race conditions with queued execution:

```python
# Session lane: one run per session at a time
# Global lane: limits overall concurrent agents
enqueue_session(session_id, lambda:
    enqueue_global(lambda:
        run_agent(...)
    )
)
```

**Benefits**:
- Prevents concurrent modifications to same session
- Global limits protect system resources
- Background runs don't block main queue

### 2.3 Multi-Agent Registry
Track and manage multiple agent configurations:

```yaml
agents:
  default:
    model: claude-3-opus
    skills: [search, ingest, web]

  researcher:
    model: claude-3-sonnet
    skills: [search, web, academic_search]
    memorySearch:
      enabled: true
      sources: [memory, sessions]

  writer:
    model: gpt-4
    skills: [write, edit, format]
```

---

## 3. Memory & Context Management

### 3.1 Session-Based Context
Structure session keys for routing:
```
agent:<agentId>:channel:<channel>:user:<userId>
agent:<agentId>:subagent:<uuid>
```

**Storage**: JSONL files with full message history, tool calls, metadata.

### 3.2 Semantic Memory Search
Vector-backed long-term memory:

```python
MemorySearchConfig:
  enabled: bool
  sources: ["memory", "sessions"]
  provider: "openai" | "local" | "gemini"
  store:
    driver: "sqlite"
    vector:
      enabled: true
  chunking:
    tokens: 400
    overlap: 50
  sync:
    onSessionStart: true
    watch: true
```

**Hybrid Search**: Combine vector similarity + text matching for better recall.

### 3.3 Context Compaction
When session grows too large:

1. **Split messages** into chunks by token share
2. **Summarize chunks** preserving decisions, TODOs, constraints
3. **Replace old turns** with compact summary
4. **Preserve recent context** (sliding window)

```
[Turn 1-5] → [Summary: "Discussed X, decided Y"]
[Turn 6-10] → [Summary: "Implemented Z, found bug in A"]
[Turn 11-15] → [Full context preserved]
```

### 3.4 Context Files (Bootstrap)
Load context files at session start:
- Docs, procedures, examples
- Channel-specific capabilities
- Agent-specific identity and rules

---

## 4. Tool Execution Patterns

### 4.1 Tool Definition with Schema
Use typed schemas for tool parameters:

```python
@tool(
    name="local_search",
    description="Search vault for relevant content",
    parameters=TypedDict("SearchParams", {
        "query": str,
        "top_k": Optional[int],
        "filter_path": Optional[str],
    })
)
def local_search(query: str, top_k: int = 5, filter_path: str = None):
    ...
```

### 4.2 Tool Policy & Security
Gate tools by:
- **Channel allowlists**: Which tools work where
- **Sender authorization**: Who can use which tools
- **Sandbox rules**: Restricted execution contexts
- **Approval flows**: Elevated commands require confirmation

```python
class ToolPolicy:
    allowlist: dict[str, list[str]]  # channel → tools
    require_approval: list[str]       # tools needing confirmation
    sandbox_only: list[str]           # restricted execution
```

### 4.3 Bash/Exec Tool Patterns
For shell execution tools:
- **PTY mode**: Interactive terminal support
- **Fallback mode**: Plain piped I/O if PTY unavailable
- **Approval gating**: Prompt before elevated commands
- **Background execution**: Long-running with send-keys
- **Process registry**: Track and cleanup children

### 4.4 Tool Composition
Wrap multiple tools into higher-level capabilities:

```python
# Composite tool that searches, then summarizes
def research_and_summarize(query: str):
    results = local_search(query)
    summary = llm_summarize(results)
    return {"results": results, "summary": summary}
```

---

## 5. Planning & Reasoning

### 5.1 Thinking Levels
Control reasoning depth:

| Level | Description | Token Budget |
|-------|-------------|--------------|
| `off` | No explicit reasoning | 0 |
| `low` | Brief thinking | ~500 |
| `medium` | Standard reasoning | ~2000 |
| `high` | Deep analysis | ~5000 |
| `xhigh` | Extensive reasoning | ~10000 |

**Configuration**: Session-persistent or per-message override.

### 5.2 Reasoning Visibility
Control what users see:
- `on`: Show thinking blocks in final reply
- `stream`: Stream reasoning during generation
- `off`: Hide thinking blocks

### 5.3 Plan-Execute Loop
```
┌─────────────────────────────────────┐
│  1. THINK: Analyze request          │
│  2. PLAN: Identify steps needed     │
│  3. ACT: Execute tools              │
│  4. OBSERVE: Check results          │
│  5. REFLECT: Adjust if needed       │
│  6. RESPOND: Generate final answer  │
└─────────────────────────────────────┘
```

### 5.4 Self-Reflection
After each turn, analyze:
- Did I achieve the intent?
- What worked? What failed?
- Should I adjust approach?
- Are there patterns to learn?

---

## 6. Error Handling & Recovery

### 6.1 Auth Profile Failover
Multi-key support with intelligent failover:

```python
AuthProfiles:
  - provider: "openai"
    profiles:
      - name: "primary"
        api_key: "sk-..."
      - name: "backup"
        api_key: "sk-..."

# On failure:
1. Mark current profile as "cooling down"
2. Try next profile in list
3. Track success/failure patterns
4. Route to last-working profile
```

### 6.2 Model Fallback Chains
```yaml
model:
  primary: claude-3-opus
  fallbacks:
    - claude-3-sonnet
    - gpt-4
    - gpt-3.5-turbo
```

### 6.3 Structured Error Types
Classify errors for appropriate handling:

```python
class AgentError:
    type: Literal["transient", "permanent", "resource", "auth"]
    message: str
    retryable: bool
    backoff_seconds: Optional[int]
```

### 6.4 Retry with Backoff
```python
async def run_with_retry(fn, max_attempts=3):
    for attempt in range(max_attempts):
        try:
            return await fn()
        except TransientError as e:
            if attempt < max_attempts - 1:
                await asyncio.sleep(2 ** attempt)
            else:
                raise
```

---

## 7. Streaming & Callbacks

### 7.1 Event-Driven Architecture
Emit structured events as they occur:

```python
class AgentCallbacks:
    on_partial_reply: Callable[[str], None]
    on_tool_start: Callable[[str, dict], None]
    on_tool_result: Callable[[str, Any], None]
    on_reasoning_stream: Callable[[str], None]
    on_block_reply: Callable[[str], None]
    on_complete: Callable[[AgentResult], None]
```

### 7.2 Progressive Rendering
Stream responses as they generate:
- Text chunks → display incrementally
- Tool calls → show spinner with tool name
- Results → render as they complete
- Reasoning → optional display/stream

### 7.3 Subscription Handler Pattern
Buffer and parse streamed chunks:

```python
class SubscriptionHandler:
    def __init__(self):
        self.buffer = ""
        self.state = "idle"

    def on_chunk(self, chunk: str):
        self.buffer += chunk
        self._parse_and_emit()

    def _parse_and_emit(self):
        # Extract complete blocks
        # Handle XML tags (<think>, <final>)
        # Emit structured events
```

---

## 8. Plugin & Extensibility

### 8.1 Skill System
Discoverable, metadata-rich capabilities:

```yaml
# skills/weather/skill.yaml
name: weather
description: Get weather forecasts and conditions
version: 1.0.0
tools:
  - get_current_weather
  - get_forecast
env:
  WEATHER_API_KEY: ${WEATHER_API_KEY}
```

### 8.2 Plugin Runtime
Extend core with:
- **Channel plugins**: New messaging surfaces
- **Skill plugins**: New agent capabilities
- **Hook plugins**: Intercept lifecycle events

### 8.3 Dynamic Tool Discovery
Runtime inspection of available tools:

```python
def discover_tools(workspace_dir: str) -> list[Tool]:
    tools = []
    for skill_path in glob(f"{workspace_dir}/skills/*/skill.yaml"):
        skill = load_skill(skill_path)
        tools.extend(skill.tools)
    return tools
```

---

## 9. Gateway & Routing

### 9.1 WebSocket Control Plane
Central daemon managing connections:

```
Client ─req:connect─→ Gateway
        ←─res(ok)───  (presence + health)

Client ─req:agent────→ Gateway
        ←─res:ack───  (runId, status)
        ←─event:agent (streaming)
        ←─res:agent─  (final)
```

### 9.2 Session Key Routing
Parse structured keys for routing decisions:

```python
def parse_session_key(key: str) -> SessionInfo:
    # agent:default:channel:slack:user:U123
    parts = key.split(":")
    return SessionInfo(
        agent=parts[1],
        channel=parts[3],
        user=parts[5] if len(parts) > 5 else None
    )
```

---

## 10. Observability & Debugging

### 10.1 Verbose Logging Modes
- `off`: Minimal logging
- `on`: Tool execution summaries
- `full`: Include tool outputs

### 10.2 Event Tracing
Log structured events for debugging:

```python
EventLog:
  - timestamp: 2024-01-15T10:30:00Z
    event: tool_call
    tool: local_search
    params: {query: "meeting notes"}
    latency_ms: 150
    status: success
```

### 10.3 Session Replay
With JSONL history, replay any session:
1. Load session file
2. Replay turns step-by-step
3. Compare outputs for regression testing

---

## Summary: Key Patterns to Adopt

| Pattern | Priority | Complexity | Impact |
|---------|----------|------------|--------|
| Sub-agent spawning | High | Medium | Parallel work |
| Context compaction | High | Medium | Long sessions |
| Thinking levels | Medium | Low | Reasoning quality |
| Auth failover | Medium | Low | Reliability |
| Streaming callbacks | Medium | Medium | UX |
| Lane-based concurrency | Medium | Medium | Safety |
| Skill system | Low | High | Extensibility |
| Gateway routing | Low | High | Multi-channel |

---

*Document generated from OpenClaw architecture analysis, 2024*
