"""Human-in-the-Loop (HITL) agent — approval gates on every tool call.

Demonstrates:
1. HITLAgent with allow_all (no-op gate — baseline)
2. HITLAgent with block_all (blocks every tool)
3. Custom review function: allow safe tools, block dangerous ones
4. Automated policy based on tool name patterns
5. Inspecting approved/rejected steps in HITLResult

All examples work offline with LocalEchoProvider (no API key needed).

Run with:
    python examples/patterns/09_hitl.py
"""

from __future__ import annotations

from brain.patterns import HITLAgent, allow_all, block_all
from brain.patterns.human_in_loop import HITLStep, Verdict
from brain.providers import LocalEchoProvider

provider = LocalEchoProvider()

TOOLS = {
    "search": lambda q: f"[search: {q}]",
    "read_file": lambda path: f"[file contents of {path}]",
    "delete_file": lambda path: f"[deleted {path}]",
    "send_email": lambda msg: f"[email sent: {msg[:40]}]",
}


# ---------------------------------------------------------------------------
# 1. allow_all — approve everything (baseline)
# ---------------------------------------------------------------------------


def demo_allow_all():
    print("=" * 60)
    print("1. allow_all — approve every tool call")
    print("=" * 60)

    agent = HITLAgent(
        tools=TOOLS,
        provider=provider,
        max_steps=4,
        review_fn=allow_all,
    )
    result = agent.run("Search for AI papers and summarise them")
    print(f"  ok={result.ok}  approved={result.approved_steps}  rejected={result.rejected_steps}")
    print(f"  Answer: {result.answer[:100]}")
    print()


# ---------------------------------------------------------------------------
# 2. block_all — block everything
# ---------------------------------------------------------------------------


def demo_block_all():
    print("=" * 60)
    print("2. block_all — reject every tool call")
    print("=" * 60)

    agent = HITLAgent(
        tools=TOOLS,
        provider=provider,
        max_steps=4,
        review_fn=block_all,
    )
    result = agent.run("Search for AI papers")
    print(f"  ok={result.ok}  approved={result.approved_steps}  rejected={result.rejected_steps}")
    # Agent proceeds without tool results when blocked
    print(f"  Answer: {result.answer[:100]}")
    print()


# ---------------------------------------------------------------------------
# 3. Custom safety policy — allow reads, block writes
# ---------------------------------------------------------------------------

SAFE_TOOLS = {"search", "read_file"}
DANGEROUS_TOOLS = {"delete_file", "send_email"}


def safety_review(step: HITLStep) -> Verdict:
    """Allow read-only tools; block destructive or communication tools."""
    if step.tool_name in DANGEROUS_TOOLS:
        return Verdict(approved=False, reason=f"Tool '{step.tool_name}' is not allowed")
    if step.tool_name in SAFE_TOOLS:
        return Verdict(approved=True)
    # Unknown tools: block by default
    return Verdict(approved=False, reason=f"Unknown tool '{step.tool_name}'")


def demo_custom_policy():
    print("=" * 60)
    print("3. Custom policy — allow reads, block writes")
    print("=" * 60)

    agent = HITLAgent(
        tools=TOOLS,
        provider=provider,
        max_steps=6,
        review_fn=safety_review,
    )
    result = agent.run(
        "Search for files about AI, read them, then delete old ones and send a summary"
    )
    print(f"  ok={result.ok}  approved={result.approved_steps}  rejected={result.rejected_steps}")
    for step in result.steps:
        verdict = "✓" if step.approved else "✗"
        print(f"    {verdict} {step.tool_name}({step.tool_input[:40]})")
    print(f"  Answer: {result.answer[:100]}")
    print()


# ---------------------------------------------------------------------------
# 4. Audit log — inspect every decision
# ---------------------------------------------------------------------------


def demo_audit_log():
    print("=" * 60)
    print("4. Full audit log")
    print("=" * 60)

    decisions: list[dict] = []

    def auditing_review(step: HITLStep) -> Verdict:
        approved = step.tool_name in SAFE_TOOLS
        verdict = Verdict(
            approved=approved,
            reason="safe" if approved else "policy_block",
        )
        decisions.append(
            {
                "tool": step.tool_name,
                "input": step.tool_input[:40],
                "approved": approved,
                "reason": verdict.reason,
            }
        )
        return verdict

    agent = HITLAgent(
        tools=TOOLS,
        provider=provider,
        max_steps=4,
        review_fn=auditing_review,
    )
    result = agent.run("Search for news and send a summary email")

    print("  Audit log:")
    for d in decisions:
        icon = "ALLOW" if d["approved"] else "BLOCK"
        print(f"    [{icon}] {d['tool']}({d['input']}) — {d['reason']}")
    summary = f"ok={result.ok}  approved={result.approved_steps}  rejected={result.rejected_steps}"
    print(f"\n  Result: {summary}")
    print()


if __name__ == "__main__":
    demo_allow_all()
    demo_block_all()
    demo_custom_policy()
    demo_audit_log()
    print("[ok] HITL demo complete.")
