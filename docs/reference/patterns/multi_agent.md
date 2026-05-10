# Multi-Agent Orchestrator

`MultiAgentOrchestrator` fans out to multiple sub-agents in parallel using `ThreadPoolExecutor`, then synthesises their outputs.

## Usage

```python
from brain.patterns import MultiAgentOrchestrator, RAGAgent, SubTask

orch = MultiAgentOrchestrator(n_decompose=3, timeout_s=30.0)

# Explicit subtasks
subtasks = [
    SubTask(name="docs",    task="Summarise the API docs",   pattern=RAGAgent(retriever=...)),
    SubTask(name="issues",  task="List open bugs",           pattern=RAGAgent(retriever=...)),
]
result = orch.run("Give me an API health report", subtasks=subtasks)

# Auto-decompose (no subtasks needed)
result = orch.run("Research three aspects of quantum computing")
```

## API Reference

::: brain.patterns.multi_agent.MultiAgentOrchestrator
    options:
      show_source: true
      members:
        - __init__
        - run

::: brain.patterns.multi_agent.SubTask

## Parallelism

Sub-agents run concurrently. Each sub-result contributes to `result.metadata["sub_results"]`:

```python
for sr in result.metadata["sub_results"]:
    print(f"[{sr['name']}] ok={sr['ok']}, answer={sr['answer'][:80]}")
```

## Boundary Policy

Use multi-agent execution only when the work splits cleanly. The supported
runtime patterns are:

- orchestrator-worker
- evaluator-optimizer

Generic swarms are intentionally out of policy. A child agent must carry
boundary metadata before it can run:

- `ownership_scope`: files, modules, or task scopes owned by the child
- `worktree_id`: isolated workspace identifier
- `mailbox_id`: channel for parent/child coordination
- `cancel_token`: explicit cancellation handle
- `synthesis_trace_id`: trace id used when merging child output

The sub-agent registry generates defaults when a caller omits them, rejects
unknown delegation patterns, and prevents two active children from owning the
same scope. Team synthesis should cite child outputs through the synthesis trace
rather than blindly merging free-form responses.

## Prompt Contract

SecondBrain also carries a Codex-style delegation contract in the parent and
child prompts when sub-agent tools are enabled. Parent agents are instructed to
do immediate critical-path work locally, delegate only independent side work,
and provide each child with:

- `ownership_scope`
- `deliverable`
- `shared_context`
- `coordination_notes`
- `verification`
- optional `exclusions`

Child agents receive those fields as trusted run context with the boundary
metadata, budget, and output contract. They are explicitly told that they are
not alone in the workspace, must not revert or overwrite user or sibling-agent
changes, and should return compact findings with sources, confidence, and
verification status for synthesis.

## When to Use

| Situation | Recommendation |
|---|---|
| Multiple independent data sources | MultiAgentOrchestrator |
| Need concurrency / speed-up | MultiAgentOrchestrator |
| Single coherent task | ReAct or Reflexion |
| Sequential dependent steps | Plan & Execute |
| Overlapping edit ownership | Split scopes first or run sequentially |
