"""Ask command — grounded Q&A via the Data Agent."""

from __future__ import annotations

import concurrent.futures
import re
from pathlib import Path

import typer
from rich.markdown import Markdown
from rich.markup import escape as rich_escape
from rich.panel import Panel

from brain.cli._factory import console, get_event_log, get_retriever
from brain.cli._input import InputResolutionError, resolve_input
from brain.config import get_settings
from brain.context_packs import ContextPackService
from brain.readiness_guidance import no_context_guidance, offline_index_guidance
from brain.runtime.readiness import (
    context_index_status,
    default_synthesis_provider_available,
    runtime_context_status,
)
from brain.utils.hidden_paths import is_hidden_path

_FALLBACK_STOPWORDS = {
    "from",
    "into",
    "list",
    "show",
    "what",
    "when",
    "where",
    "which",
    "with",
    "that",
    "this",
    "your",
    "about",
    "have",
    "were",
    "been",
    "will",
    "would",
    "could",
    "should",
    "explicit",
    "date",
    "dates",
    "deadline",
    "deadlines",
}

# Enough for a typical section. Sections are indexed at up to 1100 characters.
_PASSAGE_DISPLAY_CHARS = 700

_DATE_WORDS = ("deadline", "deadlines", "due", "date", "dates")
_EVIDENCE_FIRST_TOKENS = (*_DATE_WORDS, "explicit")


def _mentions(question: str, words: tuple[str, ...]) -> bool:
    """Whether *question* uses one of *words*. An "update" is not a "date"."""
    return re.search(rf"\b(?:{'|'.join(words)})\b", question, re.IGNORECASE) is not None


def _question_requires_evidence_first_fallback(question: str) -> bool:
    return _mentions(question, _EVIDENCE_FIRST_TOKENS)


def _fact_text(fact) -> str:
    if isinstance(fact, dict):
        return str(fact.get("content") or fact.get("text") or "")
    return str(getattr(fact, "content", getattr(fact, "text", "")))


def _fact_source(fact) -> str:
    if isinstance(fact, dict):
        return str(fact.get("source_anchor") or fact.get("path") or "")
    return str(getattr(fact, "source_anchor", getattr(fact, "path", "")))


def _extract_dates(facts: list[object]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for fact in facts:
        for match in re.findall(r"\b\d{4}-\d{2}-\d{2}\b", _fact_text(fact)):
            if match not in seen:
                seen.add(match)
                ordered.append(match)
    return ordered


def _passage_lines(text: str, limit: int = _PASSAGE_DISPLAY_CHARS) -> list[str]:
    """Return the lines of a passage to show, leaving out whole lines past *limit*.

    A list of owners cut off halfway reads as if it were complete, so the cut is
    marked and never falls inside a line unless a single line is over the limit.
    """
    shown: list[str] = []
    used = 0
    for line in text.splitlines():
        line = line.rstrip()
        if not line or line.lstrip().startswith("```"):
            continue
        if shown and used + len(line) > limit:
            shown.append("…")
            break
        if len(line) > limit:
            line = line[:limit].rstrip() + "…"
        shown.append(line)
        used += len(line)
    return shown


def _context_pack_payload(context_pack) -> dict:
    if hasattr(context_pack, "model_dump"):
        return context_pack.model_dump()
    if hasattr(context_pack, "to_dict"):
        return context_pack.to_dict()
    return dict(context_pack)


def _heuristic_answer(
    question: str, facts: list[object], *, open_loops: list[str] | None = None
) -> str:
    q = question.lower()
    if _mentions(question, _DATE_WORDS):
        dates = _extract_dates(facts)
        if dates:
            label = "Explicit dates found" if "explicit" in q else "Dates found"
            return f"{label}: {', '.join(dates)}"

    if any(token in q for token in ("decision", "decisions")):
        decisions: list[str] = []
        for fact in facts:
            for line in _fact_text(fact).splitlines():
                if "DECISION" in line.upper():
                    cleaned = line.strip().lstrip("-").strip()
                    if cleaned and cleaned not in decisions:
                        decisions.append(cleaned)
                if len(decisions) >= 3:
                    break
            if len(decisions) >= 3:
                break
        if decisions:
            return "Relevant decisions:\n" + "\n".join(f"- {item}" for item in decisions)

    if open_loops and any(token in q for token in ("open loop", "open loops", "todo", "task")):
        return "Relevant open loops:\n" + "\n".join(f"- {item}" for item in open_loops[:6])

    snippets: list[str] = []
    for fact in facts[:3]:
        lines = [
            re.sub(r"^#{1,6}\s+(.+)$", r"**\1**", line) for line in _passage_lines(_fact_text(fact))
        ]
        if lines:
            # Indented lines stay inside this bullet when rendered as Markdown.
            snippets.append("- " + "\n  ".join(lines))
    if snippets:
        return "Relevant vault evidence:\n" + "\n".join(snippets)
    return "No relevant content found in the vault."


def _scan_vault_for_facts(question: str, vault_path: Path, top_k: int) -> list[dict[str, object]]:
    tokens = [
        token
        for token in re.findall(r"[a-z0-9_]+", question.lower())
        if len(token) >= 4 and token not in _FALLBACK_STOPWORDS
    ]
    facts: list[dict[str, object]] = []
    files = [p for p in vault_path.rglob("*.md") if not is_hidden_path(p, vault_path)]
    for path in files:
        try:
            content = path.read_text(encoding="utf-8")
        except Exception:
            continue
        haystack = f"{path.name}\n{content}".lower()
        score = sum(1 for token in tokens if token in haystack)
        if tokens and score == 0:
            continue
        facts.append({"text": content, "path": str(path), "score": float(score or 1)})
    facts.sort(key=lambda fact: float(fact["score"]), reverse=True)
    return facts[:top_k]


def _render_local_fallback(question: str, top_k: int, event_log, vault_path: Path) -> None:
    settings = get_settings()
    pack_service = ContextPackService(
        db_path=settings.paths.db_path,
        state_dir=settings.paths.state_dir,
        vault_path=vault_path,
        retriever=get_retriever(),
        event_log=event_log,
    )
    pack = pack_service.build(question, top_k=top_k, persist=False)
    facts = pack.relevant_facts or _scan_vault_for_facts(
        question, vault_path=vault_path, top_k=top_k
    )
    if _mentions(question, _DATE_WORDS):
        evidence_facts = _scan_vault_for_facts(question, vault_path=vault_path, top_k=top_k)
        if evidence_facts:
            facts = [*facts, *evidence_facts]

    if not facts:
        console.print("[yellow]No relevant content found in vault.[/yellow]")
        console.print(no_context_guidance())
        raise typer.Exit(0)

    answer_text = _heuristic_answer(question, facts, open_loops=getattr(pack, "open_loops", []))
    sources = [_fact_source(fact) for fact in facts]

    console.print(Panel(f"[bold]{question}[/bold]", title="Question", border_style="blue"))
    console.print()
    console.print(Markdown(answer_text))
    console.print()
    console.print("[dim]Sources:[/dim]")
    for src in sources[:6]:
        console.print(f"  [dim]• {src}[/dim]")
    console.print("[dim]Mode: fallback local search | citations from your vault[/dim]")
    console.print(f"[dim]{offline_index_guidance()}[/dim]")

    event_log.log_answer(
        question=question,
        answer=answer_text,
        sources=sources,
        context_pack={
            "mode": "compiled_local_fallback",
            "relevant_facts": [
                {"content": _fact_text(fact), "source_anchor": _fact_source(fact)} for fact in facts
            ],
            "open_loops": getattr(pack, "open_loops", []),
        },
    )


def _eval_retrieval_background(question: str, facts: list, event_log) -> None:
    """Run heuristic retrieval-quality eval in a background thread and log result."""
    try:
        from brain.eval.llm_eval import evaluate_retrieval_quality

        score = evaluate_retrieval_quality(question, facts)
        event_log.log_event(
            event_type="eval.retrieval_quality",
            actor="eval",
            inputs={"query": question[:500]},
            outputs={
                "score": score.score,
                "label": score.label,
                "explanation": score.explanation,
                "fact_count": len(facts),
            },
            status="completed",
        )
    except Exception:
        pass


def register(app: typer.Typer) -> None:
    @app.command()
    def ask(
        question: str = typer.Argument(..., help="Question to answer from the vault"),
        top_k: int = typer.Option(
            None, "--top-k", "-k", help="Number of relevant chunks to retrieve"
        ),
        synthesize: bool = typer.Option(
            True,
            "--synthesize/--no-synthesize",
            help="Use LLM to synthesize a grounded answer (default: on)",
        ),
        provider: str = typer.Option(None, "--provider", "-p", help="LLM provider for synthesis"),
        model: str = typer.Option(None, "--model", "-m", help="Model name override"),
    ):
        """Answer a question grounded in vault content with citations.

        By default, uses the Data Agent to synthesize a full answer from all
        knowledge layers (vault, memory, annotations, code, usage patterns).

        Use --no-synthesize to get raw citations without LLM synthesis.
        """
        settings = get_settings()
        if top_k is None:
            top_k = settings.retrieval.top_k

        event_log = get_event_log()

        # Resolve @file / stdin input (e.g. sb ask @/tmp/question.txt or sb ask -)
        try:
            question = resolve_input(question)
        except InputResolutionError as exc:
            console.print(f"[red]Input error:[/red] {exc}")
            raise typer.Exit(1)

        # ----------------------------------------------------------------
        # Synthesized path: delegate to DataAgent for full context + LLM
        # ----------------------------------------------------------------
        if synthesize:
            offline_index_ready, _ = context_index_status(settings.paths.db_path)
            runtime_ready, _ = runtime_context_status(settings.paths.db_path)
            provider_ready = provider not in {None, ""} or default_synthesis_provider_available(
                settings
            )
            if provider in {None, "", "local"} and (
                not runtime_ready
                or (provider in {None, ""} and not provider_ready)
                or (
                    _question_requires_evidence_first_fallback(question) and not offline_index_ready
                )
            ):
                with console.status("[bold green]Searching vault...[/bold green]"):
                    _render_local_fallback(
                        question,
                        top_k=top_k,
                        event_log=event_log,
                        vault_path=settings.paths.vault,
                    )
                return

            from brain.cache import ResponseCache
            from brain.data_agent import DataAgent

            _cache = ResponseCache(db_path=settings.paths.state_dir / "response_cache.db")
            _cache_model = model or (
                settings.resilience.providers[0]
                if getattr(settings, "resilience", None)
                and getattr(settings.resilience, "providers", None)
                else "unknown"
            )
            _cache_messages = [{"role": "user", "content": question}]
            _cache_hit = _cache.get(_cache_model, _cache_messages, tools=[])
            if _cache_hit:
                console.print(
                    Panel(f"[bold]{question}[/bold]", title="Question", border_style="blue")
                )
                console.print()
                console.print(Markdown(_cache_hit.text))
                console.print()
                console.print(
                    f"[dim]cache:{_cache_hit.cache_tier} "
                    f"sim:{_cache_hit.similarity:.2f} | intent:cache[/dim]"
                )
                event_log.log_answer(
                    question=question,
                    answer=_cache_hit.text,
                    sources=[],
                    context_pack={
                        "mode": "response_cache",
                        "cache_tier": _cache_hit.cache_tier,
                        "similarity": _cache_hit.similarity,
                    },
                )
                return

            agent = DataAgent(
                settings=settings,
                event_log=event_log,
                provider_name=provider,
                model=model,
                top_k=max(top_k, 10),
                token_budget=3600,
            )

            with console.status("[bold green]Searching and synthesizing…[/bold green]"):
                result = agent.answer(question)

            console.print(Panel(f"[bold]{question}[/bold]", title="Question", border_style="blue"))
            console.print()
            console.print(Markdown(result.answer))
            console.print()

            if result.sources:
                console.print("[dim]Sources:[/dim]")
                for src in result.sources[:6]:
                    console.print(f"  [dim]• {src}[/dim]")

            if result.answer:
                _cache.put(
                    _cache_model,
                    _cache_messages,
                    tools=[],
                    result_text=result.answer,
                )

            meta_parts = [f"intent:{result.intent}", f"ctx:{result.context_items_used}"]
            if result.sql_executed:
                meta_parts.append(f"rows:{result.data_rows}")
            console.print(f"[dim]{' | '.join(meta_parts)}[/dim]")
            console.print(
                "[dim]Use sb chat for follow-up, or sb data-agent ask for advanced debug control.[/dim]"  # noqa: E501
            )
            event_log.log_answer(
                question=question,
                answer=result.answer,
                sources=result.sources,
                context_pack={
                    "mode": "data_agent",
                    "intent": result.intent,
                    "run_id": result.run_id,
                    "context_items_used": result.context_items_used,
                    "sql_executed": result.sql_executed,
                    "workflow_run": result.workflow_run,
                    "plan": result.plan,
                },
            )
            return

        # ----------------------------------------------------------------
        # Citation-only path (--no-synthesize): classic vault retrieval
        # ----------------------------------------------------------------
        retriever = get_retriever()
        pack_service = ContextPackService(
            db_path=settings.paths.db_path,
            state_dir=settings.paths.state_dir,
            vault_path=settings.paths.vault,
            retriever=retriever,
            event_log=event_log,
        )

        with console.status("[bold green]Searching vault...[/bold green]"):
            context_pack = pack_service.build(question, top_k=top_k, persist=False)

        if not context_pack.relevant_facts:
            console.print("[yellow]No relevant content found in vault.[/yellow]")
            console.print(no_context_guidance())
            raise typer.Exit(0)

        console.print(Panel(f"[bold]Question:[/bold] {question}", border_style="blue"))
        console.print("\n[bold green]Relevant Content:[/bold green]\n")

        for i, fact in enumerate(context_pack.relevant_facts, 1):
            score_pct = fact.score * 100
            anchor = rich_escape(f"{fact.path}::{fact.anchor}")
            console.print(f"[cyan]{i}.[/cyan] {anchor} (score: {score_pct:.1f}%)")
            for line in _passage_lines(fact.text):
                console.print(f"   {line}", markup=False)
            console.print()

        if context_pack.open_loops:
            console.print("\n[bold yellow]Related Open Loops:[/bold yellow]")
            for loop in context_pack.open_loops[:3]:
                console.print(f"  • {rich_escape(loop)}")

        if context_pack.prior_decisions:
            console.print("\n[bold magenta]Related Decisions:[/bold magenta]")
            for decision in context_pack.prior_decisions[:3]:
                console.print(f"  • {rich_escape(decision.title)}")

        sources = [f"{fact.path}::{fact.anchor}" for fact in context_pack.relevant_facts]
        event_log.log_answer(
            question=question,
            answer="(citations provided)",
            sources=sources,
            context_pack=_context_pack_payload(context_pack),
        )

        _executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        _executor.submit(
            _eval_retrieval_background,
            question,
            context_pack.relevant_facts,
            event_log,
        )
        _executor.shutdown(wait=False)

        console.print(
            "[dim]Next: sb chat for follow-up, or sb data-agent ask for advanced synthesis/debug output.[/dim]"  # noqa: E501
        )
