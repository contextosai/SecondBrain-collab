"""``sb research-brief`` — Typer commands for the ResearchBriefAgent."""

from __future__ import annotations

import json
import sys
from collections import deque
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console

console = Console()
app = typer.Typer(
    help="Run the harness-governed research brief agent (ContextOS phases 0-8)."
)


def _stderr_capture(buffer: deque[str]) -> "callable":
    """Build a stderr callback that mirrors to stderr + retains the tail.

    The SDK transport only pipes stderr when a callback is registered; without
    this the ``claude`` subprocess's complaints disappear into the void on
    crash.
    """

    def _cb(line: str) -> None:
        buffer.append(line.rstrip("\n"))
        # Mirror to the parent's stderr so live runs surface progress.
        sys.stderr.write(line)
        sys.stderr.flush()

    return _cb


def _build_agent(stage: str, percentage: Optional[float], kill_switch: Optional[Path]):
    from brain.agents.research_brief import ResearchBriefAgent
    from brain.harness import KillSwitch, Rollout, RolloutStage

    try:
        rollout_stage = RolloutStage(stage)
    except ValueError as exc:
        raise typer.BadParameter(
            f"--stage must be one of {[s.value for s in RolloutStage]}"
        ) from exc

    rollout_kwargs: dict = {"intent": "support.research.brief", "stage": rollout_stage}
    if percentage is not None:
        rollout_kwargs["percentage"] = percentage
    if kill_switch is not None:
        rollout_kwargs["kill_switch"] = KillSwitch(path=kill_switch)
    agent = ResearchBriefAgent(rollout=Rollout(**rollout_kwargs))
    # Attach a stderr capture so a subprocess crash surfaces its actual error
    # instead of disappearing behind "Check stderr output for details".
    stderr_tail: deque[str] = deque(maxlen=200)
    agent._runner._base_options.stderr = _stderr_capture(stderr_tail)
    agent._stderr_tail = stderr_tail  # type: ignore[attr-defined]
    return agent


@app.command("run")
def run_brief(
    topic: str = typer.Argument(..., help="Research topic, e.g. 'agent harness patterns'"),
    stage: str = typer.Option("full", help="shadow | canary | partial | full"),
    percentage: Optional[float] = typer.Option(None, help="Override stage default percentage."),
    kill_switch: Optional[Path] = typer.Option(
        None, help="Path to a kill-switch sentinel file (if present, agent is bypassed)."
    ),
    no_verify: bool = typer.Option(
        False, help="Skip the critic.verify pre-mark — exercises the side-effect gate."
    ),
    request_key: Optional[str] = typer.Option(
        None, help="Deterministic key for rollout bucket hashing (defaults to topic)."
    ),
    output_json: bool = typer.Option(False, "--json", help="Emit a structured JSON envelope."),
) -> None:
    """Run a research brief through all eight harness phases."""

    agent = _build_agent(stage=stage, percentage=percentage, kill_switch=kill_switch)
    try:
        result = agent.run(topic, request_key=request_key, critic_verified=not no_verify)
    except Exception:
        tail = list(getattr(agent, "_stderr_tail", []))
        if tail:
            console.print("[red]claude subprocess stderr (last lines):[/red]")
            for line in tail[-40:]:
                console.print(f"  {line}")
        raise

    if output_json:
        envelope = {
            "intent": result.contract.intent,
            "version": result.contract.version,
            "routed_to_new_agent": result.routed_to_new_agent,
            "rollout": result.rollout.describe(),
            "manifest": {
                "pack_name": result.manifest.pack_name,
                "version": result.manifest.version,
                "content_hash": result.manifest.content_hash(),
            },
            "summary": result.summary_text(),
            "decision": result.decision.to_dict() if result.decision else None,
            "report": result.report.model_dump(mode="json") if result.report else None,
        }
        console.print_json(json.dumps(envelope))
        return

    console.rule(f"[bold]research-brief: {topic}")
    console.print(f"routed_to_new_agent: {result.routed_to_new_agent}")
    console.print(f"rollout: {result.rollout.describe()}")
    console.print(
        f"manifest: {result.manifest.pack_name}@{result.manifest.version} "
        f"hash={result.manifest.content_hash()[:12]}"
    )
    if result.report is not None:
        console.print(f"evaluators: ok={result.report.ok}")
        for verdict in result.report.verdicts:
            console.print(f"  - {verdict.evaluator}: {verdict.status.value} ({verdict.message})")
    if result.decision is not None:
        console.print(f"decision: {result.decision.record_id} key={result.decision.decision_key}")
    console.rule("[bold]summary")
    console.print(result.summary_text())


@app.command("contract")
def show_contract() -> None:
    """Print the IntentContract for support.research.brief as JSON."""
    from brain.agents.research_brief import build_contract

    contract = build_contract()
    console.print_json(json.dumps(contract.to_dict()))


@app.command("manifest")
def show_manifest(topic: str = typer.Argument(...)) -> None:
    """Print the ContextPackManifest the agent would compile for *topic*."""
    from brain.agents.research_brief import ResearchBriefAgent

    agent = ResearchBriefAgent()
    manifest = agent._manifest_for_topic(topic)
    console.print_json(json.dumps(manifest.to_dict()))


def register(parent: typer.Typer) -> None:
    """Mounted from brain/cli/__init__.py."""
    parent.add_typer(app, name="research-brief")


__all__ = ["app", "register"]
