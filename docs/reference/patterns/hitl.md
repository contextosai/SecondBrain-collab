# Human-in-the-Loop Agent

`HITLAgent` adds **approval gates** to the ReAct loop. Before every tool call, a `review_fn` is called with a `HITLStep` describing the proposed action. The reviewer returns a `Verdict` — approve, reject, or approve-with-override.

This is the recommended pattern for any agentic system that touches real-world state (databases, APIs, files, external services).

## Usage

```python
from brain.patterns import HITLAgent, HITLStep, Verdict

def my_reviewer(step: HITLStep) -> Verdict:
    print(f"\nAgent wants to: {step.action}({step.action_input})")
    choice = input("Allow? [y/n]: ").strip().lower()
    return Verdict(approved=choice == "y")

agent = HITLAgent(
    tools={"delete_record": db.delete, "send_email": mailer.send},
    review_fn=my_reviewer,
)
result = agent.run("Archive all records older than 90 days")
print(result.answer)
print(f"Approved {result.approved_steps}, rejected {result.rejected_steps}")
```

## Automated policy reviewers

```python
from brain.patterns import block_tools, block_all, allow_all

# Block specific destructive tools
agent = HITLAgent(tools={...}, review_fn=block_tools("delete_record", "truncate_table"))

# Stop immediately on first rejection
agent = HITLAgent(tools={...}, review_fn=my_policy, stop_on_rejection=True)

# Override the action input (e.g. sanitise a query)
def sanitise(step: HITLStep) -> Verdict:
    safe_input = step.action_input.replace("DROP", "")
    return Verdict(approved=True, override_input=safe_input)
```

## API Reference

::: brain.patterns.human_in_loop.HITLAgent
    options:
      show_source: true
      members:
        - __init__
        - run

::: brain.patterns.human_in_loop.HITLResult

::: brain.patterns.human_in_loop.HITLStep

::: brain.patterns.human_in_loop.Verdict

::: brain.patterns.human_in_loop.allow_all
::: brain.patterns.human_in_loop.block_all
::: brain.patterns.human_in_loop.block_tools

## When to Use

| Situation | Recommendation |
|---|---|
| Agent touches real-world state | HITLAgent |
| Compliance / audit requirements | HITLAgent |
| Automated safety policy | HITLAgent + `block_tools` |
| No human in the loop needed | ReActAgent or StreamingReActAgent |
| HITL + streaming UI | Combine HITLAgent with a custom review_fn that yields events |
