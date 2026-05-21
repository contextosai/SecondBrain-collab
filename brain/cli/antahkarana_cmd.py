"""CLI commands for the Antahkarana Stack.

Commands:
    sb antahkarana status     — show registered layers and health
    sb antahkarana trace      — show impulse→impression chain for a trace
    sb antahkarana process    — run a query through the full cognitive loop
    sb antahkarana focus      — show current Manas focus object
    sb antahkarana salience   — compute salience score for a query
    sb antahkarana chitta     — memory stats and recall
    sb antahkarana goals      — list/add Sankalpa goals
    sb antahkarana karma      — show action-outcome ledger
    sb antahkarana self       — show/update Ahamkara self-model
    sb antahkarana dhyana     — start/end Dharana/Dhyana focus sessions
"""

from __future__ import annotations

import json
import time

import typer
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from brain.cli._factory import get_settings

_rc = Console()


def _get_db_path() -> str:
    return str(get_settings().paths.antahkarana_db_path)


def _build_stack():
    from brain.antahkarana.builder import build_stack

    return build_stack(_get_db_path())


def _resolve_antahkarana_llm() -> object | None:
    """Return the configured synthesis provider when available.

    The plain `sb antahkarana process` path should use the same configured
    provider surface as the rest of the CLI instead of silently staying in
    deterministic mode.
    """
    from brain.providers import make_provider
    from brain.providers.setup_hints import provider_requirement_status

    settings = get_settings()
    preferred = str(getattr(settings.chat, "default_provider", "") or "").strip().lower()
    ordered_names: list[str] = []
    for candidate in [preferred, *list(settings.resilience.providers)]:
        name = str(candidate or "").strip().lower()
        if name and name not in ordered_names:
            ordered_names.append(name)

    for provider_name in ordered_names:
        provider_ready, _provider_detail = provider_requirement_status(provider_name)
        if not provider_ready:
            continue
        try:
            model = (
                getattr(settings.chat, "default_model", None)
                if provider_name == preferred
                else None
            )
            return make_provider(provider_name=provider_name, model=model)
        except Exception:
            continue
    return None


def _build_superhuman_config():
    """Return an AntahkaranaConfig with all superhuman features enabled."""
    from brain.antahkarana.config import AntahkaranaConfig

    return AntahkaranaConfig(
        enabled=True,
        manas_enabled=True,
        chitta_enhanced=True,
        ahamkara_enabled=True,
        buddhi_enhanced=True,
        karma_enabled=True,
        sankalpa_enabled=True,
        viveka_enabled=True,
        prana_enabled=True,
        atman_enabled=True,
        cognitive_loop=True,
        # ── Extended cognitive features ─────────────────────────────────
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
        autotune_apply_immediately=False,
        gap_detection_enabled=True,
        chitta_temporal_tracking=True,
        buddhi_calibration_tracking=True,
        manas_predictive_enabled=True,
        chitta_memory_bridge_enabled=True,
        viveka_decision_history_enabled=True,
        buddhi_decision_seed_enabled=True,
    )


def _llm_generate(provider: object, prompt: str, *, max_tokens: int = 600) -> str:
    """Call an LLM provider and return the text response.

    Uses the standard ProviderResult.text field.  max_tokens is passed only
    if the provider's generate() signature accepts it (Anthropic/OpenAI do;
    Gemini does not — so we fall back to a positional-only call).
    """
    import inspect

    try:
        msgs = [{"role": "user", "content": prompt}]
        gen = provider.generate  # type: ignore[attr-defined]
        # Check whether generate() accepts max_tokens
        try:
            sig = inspect.signature(gen)
            accepts_max_tokens = "max_tokens" in sig.parameters
        except (ValueError, TypeError):
            accepts_max_tokens = False

        if accepts_max_tokens:
            resp = gen(msgs, [], max_tokens=max_tokens)
        else:
            resp = gen(msgs, [])

        text = getattr(resp, "text", None)
        if text is not None:
            return str(text).strip()
        return str(resp).strip()
    except Exception:
        return ""


def _llm_hypotheses(provider: object | None, query: str) -> list[str]:
    """Use LLM to generate 3 semantically distinct, answerable hypotheses for the query."""
    if provider is None:
        words = query.split()
        topic = " ".join(words[:4]) if len(words) >= 4 else query
        return [
            f"Adopt a phased approach: start with a pilot for {topic}, measure outcomes, then expand",  # noqa: E501
            f"Defer: {topic} requires prerequisite work (risk assessment, stakeholder buy-in) before acting",  # noqa: E501
            f"Reject the premise: the underlying problem behind '{topic}' has a simpler solution",
        ]
    prompt = (
        f"Generate exactly 3 concise, distinct hypotheses (answers/approaches) for this question:\n"
        f'"{query}"\n\n'
        "Requirements:\n"
        "- Each must be a different real strategy or stance, not just Yes/No/Maybe\n"
        "- Each ≤ 15 words\n"
        "- Return only the 3 hypotheses, one per line, no bullets or numbering"
    )
    raw = _llm_generate(provider, prompt, max_tokens=120)
    lines = [ln.strip().lstrip("•-1234567890. ") for ln in raw.splitlines() if ln.strip()]
    lines = [ln for ln in lines if 5 < len(ln) < 120]
    if len(lines) >= 3:
        return lines[:3]
    # Fallback if LLM misbehaved — generic but not query-embedding
    return [
        "Phased rollout: start with a pilot, measure outcomes, then expand",
        "Defer: gather more context and stakeholder input before deciding",
        "Alternative framing: the underlying problem may have a simpler solution",
    ]


def _llm_answer(provider: object | None, query: str, buddhi_plan: dict) -> str:
    """Use LLM to produce a real answer, informed by Buddhi's reasoning."""
    if provider is None:
        strategy = buddhi_plan.get("strategy", "direct_answer")
        action = buddhi_plan.get("best_next_action", "")
        if strategy == "search_more":
            return "Insufficient context — more information is needed before a reliable answer can be formed."  # noqa: E501
        return (
            action
            or "No substantive answer without vault context. Ingest relevant documents first."
        )

    conf = buddhi_plan.get("confidence", 0.5)
    strategy = buddhi_plan.get("strategy", "direct_answer")
    memo = str(buddhi_plan.get("decision_memo") or "")[:200]

    prompt = (
        f"You are SecondBrain, a personal knowledge system. Answer this question concisely and directly:\n"  # noqa: E501
        f'"{query}"\n\n'
        f"Internal reasoning context:\n"
        f"- Cognitive confidence: {conf:.2f}/1.0\n"
        f"- Strategy selected: {strategy}\n"
        f"- Decision notes: {memo or 'none'}\n\n"
        "Provide a direct, substantive answer (3-5 sentences). "
        "If confidence is low (<0.4), acknowledge uncertainty but still give your best assessment."
    )
    return _llm_generate(provider, prompt, max_tokens=300)


def _superhuman_process(query: str, priority: float) -> None:
    """Run a query through the full superhuman cognitive pipeline with Rich output."""
    from brain.antahkarana.buddhi.multi_hypothesis import HypothesisArena
    from brain.antahkarana.builder import build_stack
    from brain.antahkarana.contracts import LayerID, layer_display_name
    from brain.antahkarana.loop import CognitiveLoop
    from brain.providers import make_provider

    config = _build_superhuman_config()
    db_path = _get_db_path()
    settings = get_settings()

    _rc.print()
    _rc.print(
        Panel.fit(
            "[bold cyan]SecondBrain — Antahkarana Runtime Responsibility Mode[/bold cyan]\n"
            "[dim]sense · attend · align · decide · guard · learn · reflect"
            "  |  extended features active[/dim]",
            border_style="cyan",
        )
    )
    _rc.print()

    t0 = time.monotonic()

    # ── Resolve LLM provider — try configured default, then fallbacks ───
    llm: object | None = None
    provider_name: str = ""

    def _try_provider(name: str) -> bool:
        nonlocal llm, provider_name
        try:
            p = make_provider(provider_name=name, model=None)
            # Probe with a minimal call to confirm the key/server is live
            probe = p.generate([{"role": "user", "content": "ping"}], [])  # type: ignore[attr-defined]
            if getattr(probe, "text", None) is not None:
                llm = p
                provider_name = name
                return True
        except Exception:
            pass
        return False

    _candidates = [
        settings.chat.default_provider or "anthropic",
        "ollama",
        "anthropic",
        "openai",
    ]
    seen: set[str] = set()
    for _cand in _candidates:
        if _cand in seen:
            continue
        seen.add(_cand)
        if _try_provider(_cand):
            break

    if llm:
        _rc.print(f"[dim]LLM provider: [bold]{provider_name}[/bold] (live)[/dim]")
    else:
        _rc.print("[yellow]No LLM provider available — using deterministic reasoning mode[/yellow]")
        _rc.print(
            "[dim](Set ANTHROPIC_API_KEY / GOOGLE_API_KEY / OPENAI_API_KEY or run Ollama for full LLM power)[/dim]"  # noqa: E501
        )
    _rc.print()

    # ── Build stack with LLM provider ───────────────────────────────────
    stack = build_stack(db_path, config, llm_provider=llm)
    loop = CognitiveLoop(stack, config)

    # ── 1. PERCEPTION & SALIENCE ────────────────────────────────────────
    _rc.print("[bold]1/7  Perception + Attention[/bold]  [dim](Indriya → Manas)[/dim]")
    manas = stack.get_handler(LayerID.MANAS)
    salience_score = 0.0
    goal_boost = 0.0
    try:
        from brain.antahkarana.contracts import Impulse

        impulse = Impulse(
            source=LayerID.INDRIYA,
            target=LayerID.MANAS,
            kind="percept",
            payload={"content": query, "raw_text": query, "query": query},
            trace_id="superhuman-demo",
            priority=priority,
        )
        scorer = getattr(manas, "_scorer", None) or getattr(manas, "scorer", None)
        if scorer:
            salience_score = scorer.score(impulse)

        from brain.antahkarana.sankalpa.attention_steering import GoalAttentionSteerer

        goal_reg = stack.get_handler(LayerID.SANKALPA)
        if goal_reg is not None and config.sankalpa_attention_steering_enabled:
            steerer = GoalAttentionSteerer(goal_reg, config)
            goal_boost = steerer.compute_boost(impulse)
            salience_score = min(1.0, salience_score + goal_boost)
    except Exception:
        pass

    tbl = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
    tbl.add_column("", style="dim", width=26)
    tbl.add_column("")
    tbl.add_row("Raw salience", f"[cyan]{salience_score - goal_boost:.3f}[/cyan]")
    if goal_boost > 0:
        tbl.add_row("Goal-steering boost", f"[green]+{goal_boost:.3f}[/green]")
        tbl.add_row("Effective salience", f"[bold cyan]{salience_score:.3f}[/bold cyan]")
    else:
        tbl.add_row("Effective salience", f"[bold cyan]{salience_score:.3f}[/bold cyan]")
    tbl.add_row("Threshold", "[dim]0.25[/dim]")
    gate = "[green]PASS[/green]" if salience_score >= 0.25 else "[red]DEFER[/red]"
    tbl.add_row("Attention gate", gate)

    _conf_interp = (
        "[green]High — proceed[/green]"
        if salience_score >= 0.7
        else "[cyan]Medium — attend carefully[/cyan]"
        if salience_score >= 0.4
        else "[yellow]Low — minimal signal[/yellow]"
    )
    tbl.add_row("Signal quality", _conf_interp)
    _rc.print(tbl)
    _rc.print()

    # ── 2. MULTI-HYPOTHESIS REASONING ───────────────────────────────────
    _rc.print(
        "[bold]2/7  Multi-Hypothesis Reasoning[/bold]  "
        "[dim](Buddhi Arena — parallel evaluation defeats anchoring bias)[/dim]"
    )
    _rc.print("  [dim]Generating semantically distinct hypotheses via LLM...[/dim]")

    hypotheses = _llm_hypotheses(llm, query)

    arena_result = None
    try:
        buddhi = stack.get_handler(LayerID.BUDDHI)
        calibrator = getattr(buddhi, "_calibrator", None)
        contradiction_detector = getattr(buddhi, "_contradiction_detector", None)
        karma_ledger = stack.get_handler(LayerID.KARMA)

        arena = HypothesisArena(
            config,
            calibrator=calibrator,
            contradiction_detector=contradiction_detector,
            karma_ledger=karma_ledger,
        )
        arena_result = arena.evaluate(
            query,
            hypotheses,
            context_items=[{"content": h, "score": 0.7} for h in hypotheses],
            ctx={"llm_provider": llm} if llm else {},
        )
    except Exception:
        pass

    htbl = Table(box=box.SIMPLE, show_header=True, padding=(0, 1))
    htbl.add_column("#", width=2, style="dim")
    htbl.add_column("Hypothesis", width=55)
    htbl.add_column("Score", width=7, justify="right")
    htbl.add_column("", width=3, justify="center")

    if arena_result:
        for i, hs in enumerate(arena_result.scores, 1):
            is_winner = hs.hypothesis == arena_result.winner
            score_str = (
                f"[bold green]{hs.final_score:.3f}[/bold green]"
                if is_winner
                else f"[dim]{hs.final_score:.3f}[/dim]"
            )
            winner_str = "[bold green]★[/bold green]" if is_winner else ""
            htbl.add_row(str(i), hs.hypothesis[:55], score_str, winner_str)
        _rc.print(htbl)
        _rc.print(f"  [dim]Winner: [italic]{arena_result.winner[:70]}[/italic][/dim]")
        _rc.print(
            f"  [dim]Tournament confidence: [bold]{arena_result.winner_confidence:.3f}[/bold]"
            f" — calibrated by explicit comparison, not first-anchor[/dim]"
        )
    else:
        for i, h in enumerate(hypotheses, 1):
            htbl.add_row(str(i), h[:55], "—", "")
        _rc.print(htbl)
    _rc.print()

    # ── 3. FULL COGNITIVE LOOP ──────────────────────────────────────────
    _rc.print(
        "[bold]3/7  Full Cognitive Loop[/bold]  "
        "[dim](Indriya -> Manas -> Buddhi -> Viveka -> Karma -> Chitta -> Witness/Sakshi)[/dim]"  # noqa: E501
    )
    result = loop.process(
        {"query": query, "raw_text": query, "content": query},
        priority=priority,
        ctx={"llm_provider": llm} if llm else None,
    )

    layer_tbl = Table(box=box.SIMPLE, show_header=True, padding=(0, 1))
    layer_tbl.add_column("Layer", width=14)
    layer_tbl.add_column("Gate", width=10)
    layer_tbl.add_column("Confidence", width=11, justify="right")
    layer_tbl.add_column("Key outputs", width=45)

    buddhi_plan: dict = {}
    for imp in result.impressions:
        outcome_style = {
            "accepted": "green",
            "deferred": "yellow",
            "rejected": "red",
            "passed": "green",
        }.get(imp.outcome, "white")
        layer_name = str(imp.layer.value) if hasattr(imp.layer, "value") else str(imp.layer)
        layer_label = layer_display_name(layer_name)
        residue = imp.residue or {}

        # Extract meaningful key outputs per layer
        if layer_name == "buddhi":
            buddhi_plan = {
                "strategy": residue.get("decision", ""),
                "confidence": residue.get("confidence", imp.confidence),
                "best_next_action": residue.get("best_next_action", ""),
                "decision_memo": residue.get("decision_memo", ""),
                "reasoning": residue.get("reasoning", ""),
                "gaps": residue.get("gaps", []),
                "risks": residue.get("risks", []),
            }
            key_out = f"strategy={residue.get('decision', '')}  action={str(residue.get('best_next_action', ''))[:30]}"  # noqa: E501
        elif layer_name == "manas":
            key_out = f"salience={residue.get('salience', residue.get('score', '?'))}"
        elif layer_name == "atman":
            key_out = (
                f"coherence={residue.get('coherence', '?')}  quality={residue.get('quality', '?')}"
            )
        elif layer_name == "karma":
            key_out = f"action_id={str(residue.get('action_id', ''))[:12]}"
        elif layer_name == "chitta":
            mids = residue.get("memory_ids") or []
            key_out = f"{len(mids)} memories stored"
        elif layer_name == "viveka":
            key_out = "checks_passed" if residue.get("checks_passed") else "concerns raised"
        else:
            key_out = ", ".join(list(residue.keys())[:3])

        layer_tbl.add_row(
            layer_label,
            f"[{outcome_style}]{imp.outcome}[/{outcome_style}]",
            f"{imp.confidence:.3f}",
            f"[dim]{key_out}[/dim]",
        )
    _rc.print(layer_tbl)

    status_color = "red" if result.blocked else "green"
    status_text = "BLOCKED" if result.blocked else "ACCEPTED"
    _rc.print(
        f"  Result: [{status_color}]{status_text}[/{status_color}]  "
        f"Confidence: [bold]{result.confidence:.3f}[/bold]  "
        f"Trace: [dim]{result.trace_id}[/dim]"
    )

    # ── Buddhi reasoning detail ─────────────────────────────────────
    if buddhi_plan.get("strategy"):
        _rc.print(f"  Strategy: [bold]{buddhi_plan['strategy']}[/bold]")
    if buddhi_plan.get("best_next_action"):
        _rc.print(f"  Next action: [italic]{buddhi_plan['best_next_action'][:100]}[/italic]")
    if buddhi_plan.get("gaps"):
        _rc.print(
            f"  Gaps flagged: [yellow]{', '.join(str(g) for g in buddhi_plan['gaps'][:3])}[/yellow]"
        )
    if buddhi_plan.get("risks"):
        _rc.print(
            f"  Risks: [yellow]{', '.join(str(r) for r in buddhi_plan['risks'][:3])}[/yellow]"
        )

    _conf = result.confidence
    interp = (
        "[green]High — Buddhi is confident, proceed[/green]"
        if _conf >= 0.75
        else "[cyan]Medium — reasonable signal, validate key assumptions[/cyan]"
        if _conf >= 0.45
        else "[yellow]Low — insufficient context; ingest relevant vault docs first[/yellow]"
    )
    _rc.print(f"  Confidence interpretation: {interp}")
    _rc.print()

    # ── LLM-powered answer ──────────────────────────────────────────
    _rc.print("[bold]  Answer (LLM-synthesized)[/bold]")
    _rc.print("  [dim]Generating from Buddhi's plan + LLM reasoning...[/dim]")
    answer_text = _llm_answer(llm, query, buddhi_plan)
    if answer_text:
        _rc.print(Panel(answer_text, border_style="dim", padding=(0, 2)))
    _rc.print()

    # ── 4. CAUSAL CHAIN TRACE ───────────────────────────────────────────
    _rc.print("[bold]4/7  Causal Chain Trace[/bold]  [dim](impression graph walk)[/dim]")
    try:
        from brain.antahkarana.tracer import CausalChainTracer

        tracer = CausalChainTracer(db_path)
        chain = tracer.trace(result.trace_id)
        if chain and chain.steps:
            ctbl = Table(box=box.SIMPLE, show_header=True, padding=(0, 1))
            ctbl.add_column("Step", width=3, justify="right")
            ctbl.add_column("Layer", width=14)
            ctbl.add_column("Outcome", width=10)
            ctbl.add_column("Confidence", width=10, justify="right")
            for i, step in enumerate(chain.steps, 1):
                ctbl.add_row(str(i), str(step.layer), step.outcome, f"{step.confidence:.3f}")
            _rc.print(ctbl)
            if chain.root_cause:
                _rc.print(f"  Root cause: [dim]{chain.root_cause}[/dim]")
            if chain.total_confidence_drop > 0.05:
                _rc.print(
                    f"  Confidence drop across chain: [yellow]{chain.total_confidence_drop:.3f}[/yellow]"  # noqa: E501
                )
        else:
            _rc.print(
                "  [dim]Trace persists after second run — the DB builds a causal graph over time[/dim]"  # noqa: E501
            )
    except Exception as e:
        _rc.print(f"  [dim]Trace unavailable: {e}[/dim]")
    _rc.print()

    # ── 5. MEMORY OPERATIONS ────────────────────────────────────────────
    _rc.print(
        "[bold]5/7  Memory Operations[/bold]  [dim](Consolidation · Forgetting · Karma Replay)[/dim]"  # noqa: E501
    )
    chitta = stack.get_handler(LayerID.CHITTA)
    chitta_stats: dict = {}
    if chitta:
        try:
            chitta_stats = chitta.stats()
        except Exception:
            pass

    mem_tbl = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
    mem_tbl.add_column("", style="dim", width=32)
    mem_tbl.add_column("")

    mem_tbl.add_row("Chitta memory stores", "")
    for k, v in chitta_stats.items():
        if k.endswith("_count"):
            mem_tbl.add_row(f"  {k.replace('_count', '')}", f"[cyan]{v}[/cyan]")

    consolidation_result = loop.run_consolidation()
    if consolidation_result:
        promoted = len(consolidation_result.promoted)
        color = "green" if promoted > 0 else "dim"
        mem_tbl.add_row(
            "Consolidation (episodic→semantic)",
            f"[{color}]{promoted} promoted from {consolidation_result.clusters} clusters[/{color}]",
        )
    else:
        mem_tbl.add_row(
            "Consolidation", "[dim]enabled — runs when episodic memories accumulate[/dim]"
        )

    forget_report = loop.run_forgetting()
    if forget_report:
        color = "yellow" if forget_report.forgotten_count > 0 else "green"
        mem_tbl.add_row(
            "Adaptive forgetting",
            f"[{color}]{forget_report.forgotten_count} pruned · {forget_report.retained_count} retained[/{color}]",  # noqa: E501
        )
    else:
        mem_tbl.add_row("Adaptive forgetting", "[dim]enabled — age-decay pruning active[/dim]")

    karma_handler = stack.get_handler(LayerID.KARMA)
    replay_result = loop.run_karma_replay(karma_handler)
    if replay_result and replay_result.replayed:
        mem_tbl.add_row(
            "Karma replay (regret→lesson→Chitta)",
            f"[green]{len(replay_result.replayed)} lessons injected into semantic memory[/green]",
        )
    elif replay_result is not None:
        mem_tbl.add_row(
            "Karma replay", "[dim]enabled — lessons inject as you accumulate regrets[/dim]"
        )
    else:
        mem_tbl.add_row("Karma replay", "[dim]enabled — karma ledger empty[/dim]")

    synthesis_ids = loop.synthesize_memories()
    if synthesis_ids:
        mem_tbl.add_row(
            "Compound synthesis",
            f"[green]{len(synthesis_ids)} emergent insight memories created[/green]",
        )
    else:
        mem_tbl.add_row(
            "Compound synthesis",
            "[dim]enabled — synthesizes emergent insights once clusters form[/dim]",
        )
    _rc.print(mem_tbl)
    _rc.print()

    # ── 6. KNOWLEDGE GAPS ───────────────────────────────────────────────
    _rc.print("[bold]6/7  Knowledge Gap Detection[/bold]  [dim](Chitta coverage analysis)[/dim]")
    gap_report = loop.detect_knowledge_gaps()
    if gap_report and gap_report.gaps:
        gtbl = Table(box=box.SIMPLE, show_header=True, padding=(0, 1))
        gtbl.add_column("Gap topic", width=42)
        gtbl.add_column("Severity", width=8, justify="right")
        gtbl.add_column("Type", width=12)
        for g in gap_report.gaps[:5]:
            sev = getattr(g, "severity", 0.0)
            sev_color = "red" if sev > 0.7 else "yellow" if sev > 0.4 else "dim"
            gtbl.add_row(
                str(getattr(g, "topic", g))[:42],
                f"[{sev_color}]{sev:.2f}[/{sev_color}]",
                str(getattr(g, "gap_type", "unknown")),
            )
        _rc.print(gtbl)
        _rc.print(
            f"  Coverage score: [bold]{gap_report.coverage_score:.2f}[/bold] / 1.0  "
            "[dim](grows as you ingest vault docs)[/dim]"
        )
    else:
        _rc.print(
            "  [dim]No significant gaps — coverage grows as you ingest documents into the vault[/dim]"  # noqa: E501
        )
    _rc.print()

    # ── 7. DOMAIN CAPABILITY REPORT ─────────────────────────────────────
    _rc.print(
        "[bold]7/7  Domain Capability Self-Model[/bold]  "
        "[dim](Ahamkara — what I know I'm good at)[/dim]"
    )
    cap_report = loop.capability_report()
    if cap_report and (cap_report.top_domains or cap_report.weak_domains):
        cap_tbl = Table(box=box.SIMPLE, show_header=True, padding=(0, 1))
        cap_tbl.add_column("Domain", width=20)
        cap_tbl.add_column("Accuracy", width=10, justify="right")
        cap_tbl.add_column("Samples", width=9, justify="right")
        cap_tbl.add_column("Confidence adj", width=15, justify="right")
        # top_domains / weak_domains are list[str] — look up DomainStats via .domains dict
        for domain_name in (cap_report.top_domains or [])[:4]:
            ds = cap_report.domains.get(domain_name)
            if not ds:
                continue
            adj = getattr(ds, "adjustment", 0.0)
            cap_tbl.add_row(
                ds.domain,
                f"[green]{ds.accuracy:.2f}[/green]",
                str(ds.sample_count),
                f"[green]+{adj:.3f}[/green]",
            )
        for domain_name in (cap_report.weak_domains or [])[:3]:
            ds = cap_report.domains.get(domain_name)
            if not ds:
                continue
            adj = getattr(ds, "adjustment", 0.0)
            cap_tbl.add_row(
                ds.domain,
                f"[red]{ds.accuracy:.2f}[/red]",
                str(ds.sample_count),
                f"[red]{adj:.3f}[/red]",
            )
        _rc.print(cap_tbl)
        _rc.print(
            "  [dim]Confidence adjustments are applied live to Buddhi's scoring "
            "so well-known domains get higher confidence, weak ones get penalised[/dim]"
        )
    else:
        _rc.print(
            "  [dim]Tracking enabled — Ahamkara builds a domain accuracy map as you "
            "run queries. Strong domains get a confidence boost; weak ones a penalty.[/dim]"
        )
    _rc.print()

    # ── FINAL SUMMARY ───────────────────────────────────────────────────
    elapsed = time.monotonic() - t0
    _conf = result.confidence
    quality_note = (
        "Strong signal — ready to act"
        if _conf >= 0.75
        else "Moderate signal — validate before acting"
        if _conf >= 0.45
        else "Weak signal — ingest more context (sb ingest <docs>)"
    )
    _rc.print(
        Panel(
            f"[bold]Query:[/bold] {query}\n"
            f"[bold]Gate result:[/bold] [{status_color}]{status_text}[/{status_color}]  "
            f"Confidence: [bold]{result.confidence:.3f}[/bold]  ({quality_note})\n"
            f"[bold]Layers traversed:[/bold] {len(result.impressions)}  "
            f"[bold]Time:[/bold] {elapsed:.2f}s\n"
            f"[dim]Trace ID: {result.trace_id}  |  "
            f"Run `sb antahkarana trace {result.trace_id}` for raw impression log[/dim]",
            title="[bold cyan]Antahkarana Runtime Loop Complete[/bold cyan]",
            border_style="cyan",
        )
    )


def register(app: typer.Typer) -> None:
    @app.command("status")
    def status(
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Show Antahkarana Stack status and layer health."""
        from brain.antahkarana.contracts import layer_display_name

        stack = _build_stack()
        info = stack.health()
        if json_out:
            typer.echo(json.dumps(info, indent=2, default=str))
        else:
            typer.echo(f"Layers registered: {len(info['registered_layers'])}")
            for layer in info["registered_layers"]:
                health = info["layer_health"].get(layer, {})
                status_str = health.get("status", "ok") if isinstance(health, dict) else "ok"
                label = layer_display_name(layer)
                typer.echo(f"  {label:16s}  ({layer})  {status_str}")

    @app.command("trace")
    def trace(
        trace_id: str = typer.Argument(..., help="Trace ID to inspect"),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Show impulse→impression chain for a given trace."""
        from brain.antahkarana.contracts import layer_display_name

        stack = _build_stack()
        rows = stack.get_trace(trace_id)
        if json_out:
            typer.echo(json.dumps(rows, indent=2, default=str))
        else:
            if not rows:
                typer.echo(f"No impulses found for trace {trace_id}")
                return
            for row in rows:
                source = layer_display_name(str(row.get("source", "?")))
                target = layer_display_name(str(row.get("target", "?")))
                typer.echo(
                    f"  {source:>16s} -> {target:<16s}  "
                    f"kind={row.get('kind', '?'):<18s}  "
                    f"outcome={row.get('outcome', '?'):<12s}  "
                    f"confidence={row.get('confidence', '?')}"
                )

    @app.command("process")
    def process(
        query: str = typer.Argument(..., help="Question or input to process"),
        priority: float = typer.Option(0.5, "--priority", "-p", help="Priority 0-1"),
        superhuman: bool = typer.Option(
            False,
            "--superhuman",
            "-S",
            help="Enable extended cognitive features with a rich visual trace",
        ),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Run a query through the Antahkarana runtime responsibility loop.

        Use --superhuman to activate multi-hypothesis reasoning, goal steering,
        causal tracing, adaptive forgetting, karma replay, knowledge gap detection,
        and domain capability tracking — all with a rich visual breakdown.
        """
        if superhuman:
            _superhuman_process(query, priority)
            return

        from brain.antahkarana.loop import CognitiveLoop

        llm = _resolve_antahkarana_llm()
        from brain.antahkarana.builder import build_stack

        stack = build_stack(_get_db_path(), llm_provider=llm)
        loop = CognitiveLoop(stack)
        result = loop.process(
            {"query": query, "raw_text": query, "content": query},
            priority=priority,
            ctx={"llm_provider": llm} if llm else None,
        )
        if json_out:
            typer.echo(json.dumps(result.to_dict(), indent=2, default=str))
        else:
            typer.echo(f"Trace:      {result.trace_id}")
            typer.echo(f"Confidence: {result.confidence:.2f}")
            typer.echo(f"Blocked:    {result.blocked}")
            if result.block_reason:
                typer.echo(f"Reason:     {result.block_reason}")
            if result.answer:
                typer.echo(f"Answer:     {result.answer}")
            if result.plan:
                typer.echo(f"Plan:       {json.dumps(result.plan, default=str)}")
            typer.echo(f"Steps:      {len(result.impressions)} impressions")

    @app.command("focus")
    def focus(
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Show current Manas attention focus."""
        from brain.antahkarana.contracts import LayerID

        stack = _build_stack()
        handler = stack.get_handler(LayerID.MANAS)
        if handler is None:
            typer.echo("Manas layer not registered")
            raise typer.Exit(1)
        focus_obj = getattr(handler, "focus", None)
        if focus_obj is None:
            typer.echo("No focus object available")
            return
        info = focus_obj.to_dict()
        if json_out:
            typer.echo(json.dumps(info, indent=2, default=str))
        else:
            if info.get("current"):
                typer.echo(f"Focus: {info['current'].get('kind', '?')} (score={info['score']:.2f})")
                typer.echo(f"Since: {info.get('since', '?')}")
                typer.echo(f"Competing: {info.get('competing_count', 0)} alternatives")
            else:
                typer.echo("No current focus")

    @app.command("salience")
    def salience(
        text: str = typer.Argument(..., help="Text to score"),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Compute salience score for a text input (debug tool)."""
        from brain.antahkarana.contracts import Impulse, LayerID

        stack = _build_stack()
        handler = stack.get_handler(LayerID.MANAS)
        if handler is None:
            typer.echo("Manas layer not registered")
            raise typer.Exit(1)
        scorer = getattr(handler, "scorer", None)
        if scorer is None:
            typer.echo("No salience scorer available")
            return
        impulse = Impulse(
            source=LayerID.INDRIYA,
            target=LayerID.MANAS,
            kind="percept",
            payload={"content": text, "raw_text": text},
            trace_id="salience-debug",
        )
        score = scorer.score(impulse)
        if json_out:
            typer.echo(json.dumps({"text": text, "salience": score}, indent=2))
        else:
            typer.echo(f"Salience: {score:.3f}")

    @app.command("chitta")
    def chitta(
        query: str = typer.Argument(None, help="Search query (omit for stats)"),
        top_k: int = typer.Option(10, "--top-k", "-k", help="Max results"),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Chitta memory stats or recall search."""
        from brain.antahkarana.contracts import LayerID

        stack = _build_stack()
        handler = stack.get_handler(LayerID.CHITTA)
        if handler is None:
            typer.echo("Chitta layer not registered")
            raise typer.Exit(1)
        if query:
            results = handler.recall(query, top_k=top_k)
            if json_out:
                typer.echo(
                    json.dumps(
                        [
                            {
                                "id": m.id,
                                "type": m.store_type,
                                "content": m.content[:200],
                                "strength": round(m.strength, 3),
                                "importance": round(m.importance, 3),
                            }
                            for m in results
                        ],
                        indent=2,
                    )
                )
            else:
                for m in results:
                    typer.echo(
                        f"  [{m.store_type:11s}] str={m.strength:.2f} imp={m.importance:.2f}  {m.content[:80]}"  # noqa: E501
                    )
        else:
            stats = handler.stats()
            if json_out:
                typer.echo(json.dumps(stats, indent=2))
            else:
                typer.echo("Chitta Memory Stats:")
                for k, v in stats.items():
                    typer.echo(f"  {k}: {v}")

    @app.command("goals")
    def goals(
        add: str = typer.Option(None, "--add", "-a", help="Add a new goal"),
        priority: float = typer.Option(0.5, "--priority", "-p", help="Goal priority"),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """List or add Sankalpa goals."""
        from brain.antahkarana.contracts import LayerID

        stack = _build_stack()
        handler = stack.get_handler(LayerID.SANKALPA)
        if handler is None:
            typer.echo("Sankalpa layer not registered")
            raise typer.Exit(1)
        if add:
            import uuid

            from brain.antahkarana.sankalpa import Goal

            goal = Goal(id=uuid.uuid4().hex[:12], title=add, priority=priority)
            handler.add(goal)
            typer.echo(f"Goal added: {goal.id} — {goal.title}")
        else:
            active = handler.active_goals()
            if json_out:
                typer.echo(
                    json.dumps(
                        [
                            {
                                "id": g.id,
                                "title": g.title,
                                "priority": g.priority,
                                "progress": g.progress,
                                "status": g.status,
                            }
                            for g in active
                        ],
                        indent=2,
                    )
                )
            else:
                if not active:
                    typer.echo("No active goals")
                    return
                for g in active:
                    bar = "█" * int(g.progress * 10) + "░" * (10 - int(g.progress * 10))
                    typer.echo(f"  {g.id}  {bar} {g.progress:.0%}  p={g.priority:.1f}  {g.title}")

    @app.command("karma")
    def karma(
        lessons: bool = typer.Option(False, "--lessons", "-l", help="Show only lessons"),
        regrets: bool = typer.Option(False, "--regrets", "-r", help="Show only regrets"),
        actions: bool = typer.Option(False, "--actions", "-a", help="Show pending next-actions"),
        limit: int = typer.Option(20, "--limit", "-n", help="Max entries"),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Show Karma action-outcome ledger."""
        from brain.antahkarana.contracts import LayerID

        stack = _build_stack()
        handler = stack.get_handler(LayerID.KARMA)
        if handler is None:
            typer.echo("Karma layer not registered")
            raise typer.Exit(1)

        # ── Next-actions view ──
        if actions:
            pending = handler.get_pending_actions(limit=limit)
            if json_out:
                typer.echo(
                    json.dumps(
                        [
                            {
                                "id": a.id,
                                "karma_id": a.karma_id,
                                "description": a.description,
                                "source": a.source,
                                "due_date": a.due_date,
                                "goal_id": a.goal_id,
                            }
                            for a in pending
                        ],
                        indent=2,
                    )
                )
            else:
                if not pending:
                    typer.echo("No pending next-actions — all loops closed ✓")
                    return
                stats = handler.action_stats()
                typer.echo(
                    f"Pending: {stats['pending']}  Done: {stats['done']}  Dismissed: {stats['dismissed']}"  # noqa: E501
                )
                typer.echo("")
                for a in pending:
                    due = f"  due:{a.due_date}" if a.due_date else ""
                    typer.echo(f"  → {a.id[:8]}  [{a.source}]{due}  {a.description}")
            return

        if lessons:
            entries = handler.get_lessons()
        elif regrets:
            entries = handler.get_regrets()
        else:
            entries = handler.get_recent(limit=limit)
        if json_out:
            typer.echo(
                json.dumps(
                    [
                        {
                            "id": e.action_id,
                            "type": e.action_type,
                            "outcome": e.outcome,
                            "lesson": e.lesson,
                            "regret": e.regret,
                        }
                        for e in entries
                    ],
                    indent=2,
                )
            )
        else:
            if not entries:
                typer.echo("No karma entries")
                return
            for e in entries:
                marker = "⚠" if e.regret else "•"
                typer.echo(
                    f"  {marker} {e.action_id[:8]}  {e.action_type:<12s}  {e.outcome:<10s}  {e.input_summary[:60]}"  # noqa: E501
                )
                if e.lesson:
                    typer.echo(f"    lesson: {e.lesson}")

    @app.command("karma-close")
    def karma_close(
        action_id: str = typer.Argument(..., help="Next-action ID (or prefix)"),
        dismiss: bool = typer.Option(
            False, "--dismiss", "-d", help="Dismiss instead of completing"
        ),
    ) -> None:
        """Complete or dismiss a karma next-action, closing the loop."""
        from brain.antahkarana.contracts import LayerID

        stack = _build_stack()
        handler = stack.get_handler(LayerID.KARMA)
        if handler is None:
            typer.echo("Karma layer not registered")
            raise typer.Exit(1)

        # Support prefix matching
        pending = handler.get_pending_actions(limit=200)
        matches = [a for a in pending if a.id.startswith(action_id)]
        if not matches:
            typer.echo(f"No pending action matching '{action_id}'")
            raise typer.Exit(1)
        if len(matches) > 1:
            typer.echo(f"Ambiguous prefix '{action_id}' — matches {len(matches)} actions:")
            for m in matches:
                typer.echo(f"  {m.id}  {m.description[:60]}")
            raise typer.Exit(1)

        target = matches[0]
        if dismiss:
            handler.dismiss_action(target.id)
            typer.echo(f"Dismissed: {target.id[:8]}  {target.description[:60]}")
        else:
            handler.complete_action(target.id)
            typer.echo(f"Done ✓: {target.id[:8]}  {target.description[:60]}")

    @app.command("self")
    def self_model(
        set_role: str = typer.Option(None, "--set-role", help="Add/update a role"),
        set_theme: str = typer.Option(None, "--set-theme", help="Add/update a current theme"),
        set_value: str = typer.Option(None, "--set-value", help="Add/update a value"),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Show or update Ahamkara self-model."""
        from brain.antahkarana.contracts import LayerID

        stack = _build_stack()
        handler = stack.get_handler(LayerID.AHAMKARA)
        if handler is None:
            typer.echo("Ahamkara layer not registered")
            raise typer.Exit(1)
        if set_role:
            handler.update_field("role", set_role, source="explicit")
            typer.echo(f"Role added: {set_role}")
        if set_theme:
            handler.update_field("theme", set_theme, source="explicit")
            typer.echo(f"Theme added: {set_theme}")
        if set_value:
            handler.update_field("value", set_value, source="explicit")
            typer.echo(f"Value added: {set_value}")
        if not (set_role or set_theme or set_value):
            model = handler.self_model
            if json_out:
                typer.echo(json.dumps(model.to_dict(), indent=2))
            else:
                typer.echo(f"User:    {model.user_id}")
                typer.echo(f"Name:    {model.name or '(not set)'}")
                typer.echo(f"Roles:   {', '.join(r.name for r in model.roles) or '(none)'}")
                typer.echo(f"Themes:  {', '.join(model.current_themes) or '(none)'}")
                typer.echo(f"Values:  {', '.join(model.values) or '(none)'}")
                typer.echo(
                    f"Projects: {', '.join(f'{k}({v})' for k, v in model.project_ownership.items()) or '(none)'}"  # noqa: E501
                )

    @app.command("chitta-eval")
    def chitta_eval(
        min_strength: float = typer.Option(0.1, "--min-strength", help="Stale threshold"),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Run Chitta memory quality evals (staleness, contradictions)."""
        from brain.antahkarana.chitta.evals import ChittaEvalHarness
        from brain.antahkarana.chitta.tension_tracker import TensionTracker
        from brain.antahkarana.contracts import LayerID

        stack = _build_stack()
        handler = stack.get_handler(LayerID.CHITTA)
        if handler is None:
            typer.echo("Chitta layer not registered")
            raise typer.Exit(1)

        db = _get_db_path()
        tracker = TensionTracker(db)
        harness = ChittaEvalHarness(handler, tracker)
        result = harness.run_all(min_strength=min_strength)
        summary = result.summary()

        if json_out:
            typer.echo(json.dumps(summary, indent=2))
        else:
            typer.echo("Chitta Memory Eval")
            typer.echo("─" * 40)
            if result.staleness:
                s = result.staleness
                typer.echo(f"  Memories:       {s.total_memories}")
                typer.echo(f"  Stale:          {s.stale_count} ({s.stale_rate:.1%})")
                typer.echo(f"  Avg strength:   {s.avg_live_strength:.3f}")
                typer.echo(f"  Distribution:   {s.strength_histogram}")
            if result.contradiction:
                c = result.contradiction
                typer.echo(
                    f"  Contradictions: {c.unresolved_tensions} unresolved / {c.resolved_tensions} resolved"  # noqa: E501
                )
                typer.echo(f"  Rate:           {c.contradiction_rate:.3f}")
                if c.top_tensions:
                    typer.echo("  Top tensions:")
                    for t in c.top_tensions:
                        typer.echo(f"    {t['severity']:.2f}  {t['description'][:60]}")

    @app.command("narrative")
    def narrative(
        compose: bool = typer.Option(
            False, "--compose", "-c", help="Compose a fresh self-narrative now"
        ),
        history: int = typer.Option(0, "--history", "-H", help="Show last N narratives"),
        deterministic: bool = typer.Option(
            False, "--deterministic", help="Skip LLM rendering even if a provider is available"
        ),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Witness/Sakshi narrative — the cross-loop audit story.

        With no flags: show the most recently persisted narrative.
        With --compose: read current Karma+Chitta+Sankalpa state and write a new one.
        With --history N: list the last N narratives.
        """
        from brain.antahkarana.atman.narrative import AtmanNarrator
        from brain.antahkarana.config import AntahkaranaConfig
        from brain.antahkarana.contracts import LayerID
        from brain.antahkarana.db import ensure_schema

        db_path = _get_db_path()
        ensure_schema(db_path)
        cfg = AntahkaranaConfig(atman_narrative_enabled=True)
        if deterministic:
            cfg.atman_narrative_use_llm = False
        narrator = AtmanNarrator(db_path, cfg)

        if history > 0:
            rows = narrator.history(limit=history)
            if json_out:
                typer.echo(json.dumps([r.to_dict() for r in rows], indent=2, default=str))
            else:
                if not rows:
                    typer.echo("No narratives yet. Run with --compose to write one.")
                    return
                for r in rows:
                    typer.echo(f"[{r.created_at.isoformat()}] ({r.mode})")
                    typer.echo(f"  theme: {r.theme}")
            return

        if compose:
            stack = _build_stack()
            llm = _resolve_antahkarana_llm() if not deterministic else None
            ctx = {"llm_provider": llm} if llm else None
            new = narrator.compose(
                karma_ledger=stack.get_handler(LayerID.KARMA),
                chitta_store=stack.get_handler(LayerID.CHITTA),
                goal_registry=stack.get_handler(LayerID.SANKALPA),
                atman_witness=stack.get_handler(LayerID.ATMAN),
                llm_provider=llm,
                ctx=ctx,
            )
            current = new
        else:
            current = narrator.latest()
            if current is None:
                typer.echo("No narrative yet. Run `sb antahkarana narrative --compose`.")
                return

        if json_out:
            typer.echo(json.dumps(current.to_dict(), indent=2, default=str))
            return

        _rc.print(
            Panel.fit(
                current.theme,
                title=f"Witness/Sakshi ({current.mode})",
                box=box.ROUNDED,
            )
        )
        typer.echo("")
        typer.echo(current.arc)
        typer.echo("")
        if current.tensions:
            typer.echo("Tensions:")
            for t in current.tensions:
                typer.echo(f"  • {t}")
            typer.echo("")
        priors = current.priors or {}
        if priors:
            typer.echo("Priors for next loop:")
            if priors.get("alignment_focus"):
                typer.echo(f"  alignment_focus: {priors['alignment_focus']}")
            if priors.get("urgency_lift"):
                typer.echo(f"  urgency_lift:    {priors['urgency_lift']:.3f}")
            if priors.get("topic_boosts"):
                tb = ", ".join(f"{k}:{v:.2f}" for k, v in priors["topic_boosts"].items())
                typer.echo(f"  topic_boosts:    {tb}")
            if priors.get("guard_topics"):
                typer.echo(f"  guard_topics:    {', '.join(priors['guard_topics'])}")

    @app.command("deep-think")
    def deep_think(
        query: str = typer.Option(None, "--query", "-q", help="Question to judge"),
        hypothesis: list[str] = typer.Option(
            None,
            "--hypothesis",
            "-H",
            help="Candidate hypothesis (repeat to add more)",
        ),
        history: int = typer.Option(0, "--history", help="Show last N persisted judgments"),
        budget: int = typer.Option(
            0,
            "--budget",
            help="Override thinking budget tokens for this run (0 = use config default)",
        ),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Buddhi deep-think — Opus-4.7 extended-thinking judgments.

        With --history N: list the N most recent persisted judgments.
        With --query and --hypothesis (>=2): run the arena with deep-think enabled,
        anchored in the latest Witness/Sakshi narrative.
        """
        from brain.antahkarana.atman.narrative import AtmanNarrator
        from brain.antahkarana.buddhi.deep_think import DeepThinkJudge
        from brain.antahkarana.buddhi.engine import BuddhiEngine
        from brain.antahkarana.config import AntahkaranaConfig
        from brain.antahkarana.db import ensure_schema

        db_path = _get_db_path()
        ensure_schema(db_path)

        if history > 0:
            cfg = AntahkaranaConfig(buddhi_deep_think_enabled=True)
            judge = DeepThinkJudge(cfg, db_path=db_path)
            rows = judge.history(limit=history)
            if json_out:
                typer.echo(json.dumps(rows, indent=2, default=str))
                return
            if not rows:
                typer.echo("No deep-think judgments yet.")
                return
            for r in rows:
                typer.echo(
                    f"[{r['created_at']}] {r['verdict']} (Δ={r['score_adjustment']:+.3f}) "
                    f"alignment={r['alignment_check']}"
                )
                typer.echo(f"  hypothesis: {r['hypothesis'][:100]}")
                if r["key_reason"]:
                    typer.echo(f"  reason:     {r['key_reason']}")
            return

        if not query or not hypothesis or len(hypothesis) < 2:
            typer.echo(
                "Provide --query and at least two --hypothesis values, "
                "or use --history N to inspect past judgments."
            )
            raise typer.Exit(1)

        cfg = AntahkaranaConfig(
            buddhi_multi_hypothesis_enabled=True,
            buddhi_deep_think_enabled=True,
        )
        if budget > 0:
            cfg.buddhi_deep_think_budget_tokens = budget

        llm = _resolve_antahkarana_llm()
        if llm is None:
            typer.echo("No LLM provider available — deep-think requires a wired provider.")
            raise typer.Exit(2)

        narrator = AtmanNarrator(db_path, AntahkaranaConfig(atman_narrative_enabled=True))
        latest = narrator.latest()
        narrative = latest.to_dict() if latest is not None else None

        engine = BuddhiEngine.from_config(cfg, db_path=db_path)
        ctx = {"llm_provider": llm}
        result = engine.evaluate_hypotheses(query, list(hypothesis), ctx=ctx, narrative=narrative)
        if result is None:
            typer.echo("Arena returned no result.")
            raise typer.Exit(2)

        if json_out:
            typer.echo(json.dumps(result.to_dict(), indent=2, default=str))
            return

        _rc.print(
            Panel.fit(
                f"winner: {result.winner}\nscore:  {result.winner_score:.3f}",
                title=f"Buddhi arena {'(deep-think fired)' if result.deep_think_fired else ''}",
                box=box.ROUNDED,
            )
        )
        typer.echo("")
        if result.deep_think_fired:
            typer.echo(f"Gate reason: {result.deep_think_reason}")
            for j in result.deep_thinks:
                typer.echo("")
                typer.echo(f"  [{j.verdict}] {j.hypothesis[:80]}")
                typer.echo(
                    f"    Δ={j.score_adjustment:+.3f}  conf={j.confidence:.2f}  "
                    f"alignment={j.alignment_check}  guard={j.guard_triggered}"
                )
                if j.key_reason:
                    typer.echo(f"    reason: {j.key_reason}")
        typer.echo("")
        typer.echo("Ranked scores:")
        for s in result.scores:
            typer.echo(f"  {s.final_score:.3f}  {s.hypothesis[:80]}")

    @app.command("dhyana")
    def dhyana(
        start: str = typer.Option(None, "--start", "-s", help="Start focus session on topic"),
        duration: int = typer.Option(30, "--duration", "-d", help="Duration in minutes"),
        end: bool = typer.Option(False, "--end", "-e", help="End current session"),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Dharana/Dhyana focus mode — deep work sessions."""
        from brain.antahkarana.contracts import LayerID

        stack = _build_stack()
        handler = stack.get_handler(LayerID.DHYANA)
        if handler is None:
            typer.echo("Dharana/Dhyana layer not registered")
            raise typer.Exit(1)
        if start:
            session = handler.start(start, duration)
            typer.echo(
                f"Dharana/Dhyana session started: {session.topic} ({session.duration_minutes}m)"
            )
        elif end:
            buffered = handler.end()
            typer.echo(f"Session ended. {len(buffered)} buffered interrupts released.")
        else:
            if handler.session and handler.session.active:
                info = handler.session.to_dict()
                if json_out:
                    typer.echo(json.dumps(info, indent=2, default=str))
                else:
                    typer.echo(f"Active session: {info['topic']}")
                    typer.echo(f"Remaining: {info['remaining_minutes']}m")
                    typer.echo(f"Buffered: {info['buffered_interrupts']} interrupts")
            else:
                typer.echo("No active Dharana/Dhyana session")
