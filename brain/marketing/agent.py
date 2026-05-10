"""MarketerAgent — kernel-native marketing run wrapper.

Uses kernel RunContext and MemoryBundle at entry. Delegates to run_marketer
with lineage_override (trace_id, run_id) for decision record lineage.
"""

from __future__ import annotations

from pathlib import Path

from brain.kernel import MemoryBundle, RunContext, RunBudget, SafetyMode
from brain.marketing.orchestrator import run_marketer, MarketingRunResult


AGENT_NAME = "marketer"
AGENT_VERSION = "1.0.0"


class MarketerAgent:
    """Kernel-native marketer agent. Creates RunContext and MemoryBundle at entry."""

    def run(
        self,
        brief_text: str,
        *,
        mode: str = "plan",
        dry_run: bool = True,
        user_id: str | None = None,
        seed: int = 42,
        out_path: Path | None = None,
        simulate: bool = True,
        session_id: str = "",
    ) -> MarketingRunResult:
        """Run the marketer pipeline with kernel RunContext and MemoryBundle."""
        ctx = RunContext.create(
            agent_name=AGENT_NAME,
            intent="marketing-campaign",
            user_sid=user_id or "",
            session_id=session_id or "marketer",
            safety_mode=SafetyMode.NORMAL,
            budget=RunBudget(max_tool_calls=200),
        )
        _ = MemoryBundle.create(
            trace_id=ctx.trace_id,
            session_id=ctx.session_id,
        )
        lineage_override = {
            "run_id": ctx.run_id,
            "trace_id": ctx.trace_id,
            "session_id": ctx.session_id or "",
        }
        result = run_marketer(
            brief_text=brief_text,
            mode=mode,
            dry_run=dry_run,
            user_id=user_id,
            seed=seed,
            out_path=out_path,
            simulate=simulate,
            lineage_override=lineage_override,
        )
        return result
