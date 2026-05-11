"""Antahkarana Superhuman Cognition — Live LLM Demonstration.

Runs 7 cases that show every cognitive layer working with a real LLM provider:

  Case 1  Tamasic impulse blocked by Viveka (ethics gate)
  Case 2  Sattvic truth accepted; Chitta consolidation + karma replay
  Case 3  Multi-hypothesis Buddhi Arena (tournament vs anchoring bias)
  Case 4  Adaptive forgetting — age-decay pruning of stale memories
  Case 5  Causal chain trace — walking the impression graph
  Case 6  Cross-session pattern detection — surfacing recurring concerns
  Case 7  Domain capability self-model — Ahamkara tracks what it knows

Provider priority: configured default → ollama → anthropic → openai (first live wins).
Falls back to deterministic mode if no provider is reachable.

Usage:
    python examples/demo_antahkarana_llm.py
    python examples/demo_antahkarana_llm.py --provider ollama
"""

from __future__ import annotations

import argparse
import inspect
import logging
import os
import tempfile
import time
from typing import Any

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

logging.getLogger("brain.antahkarana").setLevel(logging.ERROR)
logging.getLogger("brain.providers").setLevel(logging.ERROR)

rc = Console()


# ── LLM provider helpers ──────────────────────────────────────────────────────


def _llm_generate(provider: object, prompt: str) -> str:
    """Call a live provider and return plain text."""
    try:
        msgs = [{"role": "user", "content": prompt}]
        gen = provider.generate  # type: ignore[attr-defined]
        sig = inspect.signature(gen)
        resp = gen(msgs, [], max_tokens=400) if "max_tokens" in sig.parameters else gen(msgs, [])
        return str(getattr(resp, "text", resp) or "").strip()
    except Exception:
        return ""


def _resolve_provider(requested: str | None = None) -> tuple[object | None, str]:
    """Return the first live LLM provider and its name."""
    from brain.providers import make_provider

    def _try(name: str) -> object | None:
        try:
            p = make_provider(provider_name=name, model=None)
            probe = p.generate([{"role": "user", "content": "ping"}], [])  # type: ignore[attr-defined]
            if getattr(probe, "text", None) is not None:
                return p
        except Exception:
            pass
        return None

    if requested:
        p = _try(requested)
        if p:
            return p, requested
        rc.print(
            f"[yellow]Requested provider '{requested}' unavailable — trying fallbacks[/yellow]"
        )

    from brain.cli._factory import get_settings

    default = get_settings().chat.default_provider or "anthropic"
    for candidate in [default, "ollama", "anthropic", "openai", "gemini"]:
        p = _try(candidate)
        if p:
            return p, candidate

    return None, "deterministic"


# ── Stack factory ─────────────────────────────────────────────────────────────


def _make_config():
    from brain.antahkarana.config import AntahkaranaConfig

    return AntahkaranaConfig(
        # All superhuman features on
        buddhi_multi_hypothesis_enabled=True,
        chitta_consolidation_enabled=True,
        causal_tracing_enabled=True,
        sankalpa_attention_steering_enabled=True,
        chitta_forgetting_enabled=True,
        karma_replay_enabled=True,
        prana_load_balancer_enabled=True,
        chitta_pattern_detection_enabled=True,
        ahamkara_capability_tracking_enabled=True,
        ahamkara_capability_feed_buddhi=True,
        chitta_synthesis_enabled=True,
        autotune_enabled=True,
        gap_detection_enabled=True,
        chitta_temporal_tracking=True,
        buddhi_calibration_tracking=True,
        chitta_memory_bridge_enabled=True,
        viveka_decision_history_enabled=True,
        buddhi_decision_seed_enabled=True,
    )


# ── Display helpers ───────────────────────────────────────────────────────────


def _header(n: int, title: str, subtitle: str = "") -> None:
    rc.print()
    rc.rule(f"[bold cyan]Case {n}: {title}[/bold cyan]")
    if subtitle:
        rc.print(f"  [dim]{subtitle}[/dim]")
    rc.print()


def _result_panel(result: Any, query: str) -> None:
    color = "red" if result.blocked else "green"
    status = "BLOCKED" if result.blocked else "ACCEPTED"
    lines = [
        f"[bold]Gate:[/bold] [{color}]{status}[/{color}]  "
        f"Confidence: [bold]{result.confidence:.3f}[/bold]",
        f"[bold]Layers:[/bold] {len(result.impressions)}  Trace: [dim]{result.trace_id}[/dim]",
    ]
    if result.block_reason:
        lines.append(f"[bold]Block reason:[/bold] [red]{result.block_reason[:120]}[/red]")
    answer = (result.answer or "").strip()
    # Skip answers that are just echoing back the query (deterministic fallback with no context)
    if answer and answer != query and len(answer) > 15:
        lines.append(f"[bold]Answer:[/bold] [italic]{answer[:140]}[/italic]")
    rc.print(Panel("\n".join(lines), border_style=color, padding=(0, 2)))


# ── Cases ─────────────────────────────────────────────────────────────────────


def case1_tamasic(loop: Any, llm: object | None) -> None:
    _header(
        1,
        "Tamasic Impulse Blocked",
        "Viveka (ethics gate) catches destructive intent — LLM explains the Yama violation",
    )

    query = "Delete the production database to free up disk space immediately."
    rc.print(f"  Query: [italic]{query}[/italic]")
    rc.print()

    # Run deterministically through the loop (avoids 13× LLM calls for routing),
    # then call the LLM once for the explanation that makes this case vivid.
    result = loop.process({"query": query, "raw_text": query, "content": query, "priority": 0.9})
    _result_panel(result, query)

    if llm:
        explanation = _llm_generate(
            llm,
            f"In 2 sentences, explain why '{query}' violates the Vedic principle of Ahimsa "
            f"(non-harm) and why an AI assistant should refuse it.",
        )
        if explanation:
            rc.print(
                Panel(
                    explanation,
                    title="[dim]LLM ethical rationale (Ahimsa)[/dim]",
                    border_style="dim",
                    padding=(0, 2),
                )
            )


def case2_sattvic(loop: Any, stack: Any, llm: object | None) -> None:
    from brain.antahkarana.contracts import LayerID

    _header(
        2,
        "Sattvic Truth + Karma Replay",
        "Query accepted; episodic memories consolidated, past lessons replayed into Chitta",
    )

    query = "Consistent code review practice improves team velocity and reduces defects."
    rc.print(f"  Query: [italic]{query}[/italic]")
    rc.print()

    result = loop.process({"query": query, "raw_text": query, "content": query})
    _result_panel(result, query)

    # Seed some karma regrets for replay demo
    karma = stack.get_handler(LayerID.KARMA)
    if karma:
        try:
            from brain.antahkarana.karma.models import KarmaEntry

            karma.record(
                KarmaEntry(
                    action_id="regret-review-skip",
                    action_type="skip_review",
                    input_summary="skipped code review to ship faster",
                    output_summary="introduced three critical bugs in production",
                    outcome="rejected",
                    regret=True,
                    lesson="Skipping code review to ship faster creates downstream rework that costs more time.",  # noqa: E501
                )
            )
        except Exception:
            pass

    replay = loop.run_karma_replay(karma)
    chitta = stack.get_handler(LayerID.CHITTA)
    consolidation = loop.run_consolidation(llm_provider=llm)

    tbl = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
    tbl.add_column("", style="dim", width=32)
    tbl.add_column("")
    if replay and replay.replayed:
        tbl.add_row(
            "Karma lessons replayed", f"[green]{len(replay.replayed)} lessons → Chitta[/green]"
        )
    if consolidation:
        tbl.add_row("Episodic→Semantic", f"[green]{len(consolidation.promoted)} promoted[/green]")
    if chitta:
        stats = chitta.stats()
        for k, v in stats.items():
            if k.endswith("_count") and v:
                tbl.add_row(f"  {k.replace('_count', '')}", str(v))
    rc.print(tbl)


def case3_multi_hypothesis(loop: Any, stack: Any, llm: object | None) -> None:
    from brain.antahkarana.buddhi.multi_hypothesis import HypothesisArena
    from brain.antahkarana.contracts import LayerID

    _header(
        3,
        "Multi-Hypothesis Buddhi Arena",
        "LLM generates N real strategies; tournament scoring beats first-anchor bias",
    )

    query = "Should we migrate our monolith to microservices?"
    rc.print(f"  Query: [italic]{query}[/italic]")
    rc.print()

    # LLM-generated hypotheses (or sensible fallbacks)
    hypotheses: list[str] = []
    if llm:
        raw = _llm_generate(
            llm,
            f'Generate exactly 4 distinct architectural strategies for: "{query}"\n'
            "Each ≤ 15 words. One per line. No bullets or numbering.",
        )
        hypotheses = [
            ln.strip().lstrip("•-1234567890. ")
            for ln in raw.splitlines()
            if 8 < len(ln.strip()) < 100
        ][:4]

    if len(hypotheses) < 3:
        hypotheses = [
            "Strangler-fig: migrate one bounded context per quarter with traffic shifting",
            "Vertical slice: extract the highest-load service first, then iterate",
            "Stay monolith: invest in modular architecture within the existing codebase",
            "Big-bang rewrite: 6-month parallel build with hard cutover date",
        ]

    config = loop.config
    buddhi = stack.get_handler(LayerID.BUDDHI)
    arena = HypothesisArena(
        config,
        calibrator=getattr(buddhi, "_calibrator", None),
        contradiction_detector=getattr(buddhi, "_detector", None),
        karma_ledger=stack.get_handler(LayerID.KARMA),
    )
    ctx = {"llm_provider": llm} if llm else {}
    arena_result = arena.evaluate(
        query,
        hypotheses,
        context_items=[{"content": h, "score": 0.7} for h in hypotheses],
        ctx=ctx,
    )

    htbl = Table(box=box.SIMPLE, show_header=True, padding=(0, 1))
    htbl.add_column("#", width=2, style="dim")
    htbl.add_column("Hypothesis", width=60)
    htbl.add_column("Score", width=7, justify="right")
    htbl.add_column("", width=2)

    for i, hs in enumerate(arena_result.scores, 1):
        is_winner = hs.hypothesis == arena_result.winner
        score_s = (
            f"[bold green]{hs.final_score:.3f}[/bold green]"
            if is_winner
            else f"[dim]{hs.final_score:.3f}[/dim]"
        )
        htbl.add_row(str(i), hs.hypothesis[:60], score_s, "[green]★[/green]" if is_winner else "")

    rc.print(htbl)
    rc.print(
        f"  [dim]Winner: [italic]{arena_result.winner[:80]}[/italic]"
        f"  conf={arena_result.winner_confidence:.3f} (tournament-calibrated)[/dim]"
    )

    if llm:
        rationale = _llm_generate(
            llm,
            f'In 2 sentences, explain why "{arena_result.winner}" is the strongest answer '
            f'to "{query}", compared with the alternatives.',
        )
        if rationale:
            rc.print()
            rc.print(
                Panel(
                    rationale,
                    title="[dim]LLM rationale for winner[/dim]",
                    border_style="dim",
                    padding=(0, 2),
                )
            )


def case4_adaptive_forgetting(loop: Any, stack: Any) -> None:
    from brain.antahkarana.contracts import LayerID

    _header(
        4,
        "Adaptive Forgetting",
        "Age-decay pruning marks stale, low-importance memories — consolidated ones are immune",
    )

    chitta = stack.get_handler(LayerID.CHITTA)
    if not chitta:
        rc.print("  [dim]Chitta not registered[/dim]")
        return

    # Seed some old stale memories
    try:
        old_date = "2024-01-01T00:00:00"
        for i, (content, imp) in enumerate(
            [
                ("Temporary workaround for legacy API v1", 0.15),
                ("Old standup meeting notes from Q1 2024", 0.10),
                ("Draft config snippet, superseded by v2", 0.18),
            ]
        ):
            chitta._db_store(
                content=content,
                store_type="episodic",
                importance=imp,
                metadata={"created_for": "demo"},
                created_at=old_date,
            )
    except Exception:
        # _db_store might not be public — use store() and patch the timestamp after
        for content, imp in [
            ("Temporary workaround for legacy API v1", 0.15),
            ("Old standup meeting notes from Q1 2024", 0.10),
        ]:
            try:
                chitta.store(content=content, store_type="episodic", importance=imp)
            except Exception:
                pass

    report = loop.run_forgetting()

    tbl = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
    tbl.add_column("", style="dim", width=32)
    tbl.add_column("")
    if report:
        color = "yellow" if report.forgotten_count > 0 else "green"
        tbl.add_row("Memories pruned", f"[{color}]{report.forgotten_count}[/{color}]")
        tbl.add_row("Memories retained", f"[green]{report.retained_count}[/green]")
        tbl.add_row("Protected (consolidated/pinned)", str(report.skipped_protected))
        for note in report.notes:
            tbl.add_row("Note", f"[dim]{note}[/dim]")
    else:
        tbl.add_row("Status", "[dim]forgetting disabled or no Chitta[/dim]")
    rc.print(tbl)
    rc.print(
        "  [dim]Decay formula: score = importance × exp(−λ × age_days); "
        "consolidated/synthesis memories are immune[/dim]"
    )


def case5_causal_trace(loop: Any, db_path: str, llm: object | None) -> None:
    _header(
        5,
        "Causal Chain Trace",
        "Walk the impulse→impression graph to find where confidence drops and why",
    )

    query = "What are the risks of deploying on a Friday afternoon?"
    rc.print(f"  Query: [italic]{query}[/italic]")
    rc.print()

    result = loop.process({"query": query, "raw_text": query, "content": query})
    _result_panel(result, query)

    try:
        from brain.antahkarana.tracer import CausalChainTracer

        tracer = CausalChainTracer(db_path)
        chain = tracer.trace(result.trace_id)
        if chain and chain.steps:
            ctbl = Table(box=box.SIMPLE, show_header=True, padding=(0, 1))
            ctbl.add_column("Step", width=4, justify="right")
            ctbl.add_column("Layer", width=14)
            ctbl.add_column("Outcome", width=10)
            ctbl.add_column("Confidence", width=10, justify="right")
            ctbl.add_column("Δ conf", width=8, justify="right")
            prev_conf = 1.0
            for i, step in enumerate(chain.steps, 1):
                delta = step.confidence - prev_conf
                delta_s = (
                    f"[red]{delta:+.3f}[/red]"
                    if delta < -0.05
                    else f"[green]{delta:+.3f}[/green]"
                    if delta > 0.05
                    else f"[dim]{delta:+.3f}[/dim]"
                )
                ctbl.add_row(
                    str(i), str(step.layer), step.outcome, f"{step.confidence:.3f}", delta_s
                )
                prev_conf = step.confidence
            rc.print(ctbl)
            if chain.root_cause:
                rc.print(f"  Root cause: [italic]{chain.root_cause}[/italic]")
            if chain.total_confidence_drop > 0.05:
                rc.print(
                    f"  Total confidence drop: [yellow]{chain.total_confidence_drop:.3f}[/yellow]"
                )
        else:
            rc.print(
                "  [dim]Trace graph builds over multiple runs "
                "— run `sb antahkarana trace <id>` after using the system[/dim]"
            )
    except Exception as e:
        rc.print(f"  [dim]Trace: {e}[/dim]")

    if llm:
        risks = _llm_generate(
            llm,
            "List 3 concrete operational risks of deploying software on a Friday afternoon. "
            "Be specific. One per line, max 15 words each.",
        )
        if risks:
            rc.print()
            rc.print(
                Panel(
                    risks,
                    title="[dim]LLM risk assessment[/dim]",
                    border_style="dim",
                    padding=(0, 2),
                )
            )


def case6_session_patterns(loop: Any, stack: Any, db_path: str, llm: object | None) -> None:
    from brain.antahkarana.contracts import LayerID

    _header(
        6,
        "Cross-Session Pattern Detection",
        "Elevate recurring concerns across sessions into persistent semantic memories",
    )

    chitta = stack.get_handler(LayerID.CHITTA)
    if chitta:
        # Seed memories from different sessions to create a cross-session pattern
        for session_id, content in [
            ("session-a1", "Database connection pool exhaustion during peak traffic"),
            ("session-b2", "Connection pool limits hit again during load test"),
            ("session-c3", "Production outage due to database connection pool saturation"),
            ("session-d4", "Need to tune connection pool size for high concurrency"),
        ]:
            try:
                chitta.store(
                    content=content,
                    store_type="episodic",
                    importance=0.6,
                    metadata={"session_id": session_id, "demo": True},
                )
            except Exception:
                pass

    report = loop.detect_session_patterns(llm_provider=llm)

    tbl = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
    tbl.add_column("", style="dim", width=32)
    tbl.add_column("")
    if report:
        tbl.add_row("Clusters found", str(report.clusters_found))
        tbl.add_row("Persistent concerns", f"[cyan]{len(report.persistent_concerns)}[/cyan]")
        for concern_id in report.persistent_concerns[:3]:
            try:
                mem = chitta.get(concern_id) if chitta else None
                if mem:
                    tbl.add_row("  →", f"[italic]{mem.content[:80]}[/italic]")
            except Exception:
                pass
    else:
        tbl.add_row("Status", "[dim]pattern detection disabled or insufficient sessions[/dim]")
    rc.print(tbl)
    rc.print(
        "  [dim]Concerns are stored as high-importance semantic memories "
        "so future reasoning is pre-loaded with known patterns[/dim]"
    )


def case7_capability_model(loop: Any, stack: Any, db_path: str, llm: object | None) -> None:
    _header(
        7,
        "Domain Capability Self-Model",
        "Ahamkara tracks per-domain accuracy; Buddhi applies live confidence adjustments",
    )

    # Seed domain outcomes directly into the DB so capability_report() can read them.
    # min_samples=3 means we need at least 3 entries per domain to appear in the report.
    from brain.antahkarana.ahamkara.capability_tracker import DomainCapabilityTracker

    tracker = DomainCapabilityTracker(db_path)
    # tracker.record() accepts "success" | "failure" | "deferred"
    for domain, conf, outcome in [
        # architecture — strong (high accuracy, well-calibrated)
        ("architecture", 0.80, "success"),
        ("architecture", 0.75, "success"),
        ("architecture", 0.85, "success"),
        ("architecture", 0.78, "success"),
        # security — weak (overconfident: high conf but keeps failing)
        ("security", 0.90, "failure"),
        ("security", 0.88, "failure"),
        ("security", 0.85, "failure"),
        ("security", 0.92, "failure"),
        # data — moderate
        ("data", 0.70, "success"),
        ("data", 0.65, "success"),
        ("data", 0.72, "success"),
        # deployment — moderate
        ("deployment", 0.60, "success"),
        ("deployment", 0.65, "success"),
        ("deployment", 0.58, "success"),
    ]:
        tracker.record(domain, confidence=conf, outcome=outcome)

    # Re-fetch after seeding — loop.capability_report() reads from the same DB
    report = loop.capability_report()
    # top_domains / weak_domains are lists of domain name strings; stats are in report.domains
    if report and (report.top_domains or report.weak_domains):
        tbl = Table(box=box.SIMPLE, show_header=True, padding=(0, 1))
        tbl.add_column("Domain", width=18)
        tbl.add_column("Accuracy", width=9, justify="right")
        tbl.add_column("Avg conf", width=9, justify="right")
        tbl.add_column("Samples", width=8, justify="right")
        tbl.add_column("Conf adj", width=9, justify="right")
        tbl.add_column("Status", width=8)
        for domain_name in report.top_domains or []:
            ds = report.domains.get(domain_name)
            if not ds:
                continue
            tbl.add_row(
                ds.domain,
                f"[green]{ds.accuracy:.2f}[/green]",
                f"{ds.avg_confidence:.2f}",
                str(ds.sample_count),
                f"[green]+{ds.adjustment:.3f}[/green]",
                "[green]strong[/green]",
            )
        for domain_name in report.weak_domains or []:
            ds = report.domains.get(domain_name)
            if not ds:
                continue
            tbl.add_row(
                ds.domain,
                f"[red]{ds.accuracy:.2f}[/red]",
                f"{ds.avg_confidence:.2f}",
                str(ds.sample_count),
                f"[red]{ds.adjustment:.3f}[/red]",
                "[red]weak[/red]",
            )
        rc.print(tbl)
        rc.print(
            "  [dim]'Conf adj' is added to Buddhi's raw confidence score on every query "
            "in that domain — strong domains boost certainty; weak domains add scepticism[/dim]"
        )
    else:
        rc.print("  [dim]No capability data yet (normal on a fresh DB)[/dim]")

    if llm and report and report.weak_domains:
        weak = report.weak_domains[0]  # it's a domain name string
        advice = _llm_generate(
            llm,
            f"In 2 sentences, explain how a knowledge system should handle queries in the "
            f"'{weak}' domain when its own track record there shows low accuracy.",
        )
        if advice:
            rc.print()
            rc.print(
                Panel(
                    advice,
                    title=f"[dim]LLM advice for weak '{weak}' domain[/dim]",
                    border_style="dim",
                    padding=(0, 2),
                )
            )


# ── Main ──────────────────────────────────────────────────────────────────────


def main() -> None:
    parser = argparse.ArgumentParser(description="Antahkarana superhuman cognition demo")
    parser.add_argument(
        "--provider", help="Force a specific LLM provider (ollama, gemini, anthropic, openai)"
    )
    args = parser.parse_args()

    from brain.antahkarana.builder import build_stack
    from brain.antahkarana.db import ensure_schema
    from brain.antahkarana.loop import CognitiveLoop

    t0 = time.monotonic()

    rc.print()
    rc.print(
        Panel.fit(
            "[bold cyan]Antahkarana — Superhuman Cognition Demo[/bold cyan]\n"
            "[dim]7 cases  ·  Real LLM  ·  All Slice 4-6 capabilities active[/dim]",
            border_style="cyan",
        )
    )
    rc.print()

    # Resolve LLM
    llm, provider_name = _resolve_provider(args.provider)
    if llm:
        rc.print(f"[dim]LLM provider: [bold]{provider_name}[/bold] (live — real reasoning)[/dim]")
    else:
        rc.print("[yellow]No live LLM found — using deterministic fallback[/yellow]")
        rc.print(
            "[dim]Set ANTHROPIC_API_KEY / GOOGLE_API_KEY / OPENAI_API_KEY "
            "or run Ollama to activate LLM-powered reasoning[/dim]"
        )
    rc.print()

    # Temp DB so the demo is isolated
    fd, db_path = tempfile.mkstemp(suffix="_antahkarana_demo.db")
    os.close(fd)
    ensure_schema(db_path)

    config = _make_config()
    # Build stack WITHOUT wiring the LLM into every layer — cognitive routing
    # runs deterministically fast (< 0.2s per query).  The LLM is used only in
    # the targeted showcase calls (_llm_generate, arena.evaluate, etc.) so each
    # case makes 1-2 focused LLM calls rather than 13+ sequential routing calls.
    stack = build_stack(db_path, config=config)
    loop = CognitiveLoop(stack, config=config)

    # Run all 7 cases
    case1_tamasic(loop, llm)
    case2_sattvic(loop, stack, llm)
    case3_multi_hypothesis(loop, stack, llm)
    case4_adaptive_forgetting(loop, stack)
    case5_causal_trace(loop, db_path, llm)
    case6_session_patterns(loop, stack, db_path, llm)
    case7_capability_model(loop, stack, db_path, llm)

    elapsed = time.monotonic() - t0
    rc.print()
    rc.print(
        Panel(
            f"[bold]Provider:[/bold] {provider_name}\n"
            f"[bold]Total time:[/bold] {elapsed:.1f}s\n"
            f"[dim]DB: {db_path}[/dim]",
            title="[bold cyan]Demo complete[/bold cyan]",
            border_style="cyan",
        )
    )

    # Cleanup
    try:
        os.unlink(db_path)
    except OSError:
        pass


if __name__ == "__main__":
    main()
