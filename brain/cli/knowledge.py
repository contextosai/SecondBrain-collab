"""Knowledge inspection commands for promoted refinery records."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer

from brain.cli._factory import _ensure_initialized, console, get_artifact_store, get_capture_store
from brain.db.topology import StateDatabase, resolve_db_path
from brain.decisions import DecisionCatalog
from brain.knowledge import EvidenceRepository, FactRepository, WorkflowRepository
from brain.knowledge.assimilation_store import KnowledgeAssimilationStore
from brain.knowledge.manan import build_manan_record, reflection_sections
from brain.knowledge.maturity import score_knowledge_maturity
from brain.knowledge.nididhyasan import build_nididhyasan_record, implementation_sections
from brain.knowledge.schemas import ImplementationType, SourceAuthority
from brain.knowledge.shravan import build_shravan_record, intake_sections


def _emit_json(payload: object) -> None:
    typer.echo(json.dumps(payload, indent=2, default=str))


def _assimilation_store() -> KnowledgeAssimilationStore:
    settings = _ensure_initialized()
    return KnowledgeAssimilationStore(settings.paths.db_path)


def _read_optional_file(path: Path | None) -> str | None:
    if path is None:
        return None
    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")
    return path.read_text(encoding="utf-8")


def _maturity_payload(store: KnowledgeAssimilationStore, shravan_id: str) -> dict[str, object]:
    maturity = store.maturity_for_shravan(shravan_id)
    return maturity.model_dump(mode="json") if maturity else {}


def register(app: typer.Typer) -> None:
    shravan_app = typer.Typer(help="Shravan: source-aware knowledge intake.")
    manan_app = typer.Typer(help="Manan: reflection, questions, and synthesis.")
    nididhyasan_app = typer.Typer(help="Nididhyasan: convert reflection into practice.")
    app.add_typer(shravan_app, name="shravan")
    app.add_typer(manan_app, name="manan")
    app.add_typer(nididhyasan_app, name="nididhyasan")

    @shravan_app.command("add")
    def shravan_add(
        content: Optional[str] = typer.Argument(
            None, help="Inline content to preserve as source-aware intake"
        ),
        file: Optional[Path] = typer.Option(None, "--file", "-f", help="Read intake from file"),
        capture_id: Optional[str] = typer.Option(
            None, "--capture-id", help="Build intake from an existing capture id"
        ),
        source_type: str = typer.Option("manual", "--source", help="Source type"),
        title: Optional[str] = typer.Option(None, "--title", "-t", help="Source title"),
        authority: SourceAuthority = typer.Option(
            SourceAuthority.UNKNOWN, "--authority", help="Source authority level"
        ),
        lineage: Optional[str] = typer.Option(None, "--lineage", help="Source lineage"),
        source_ref: Optional[str] = typer.Option(None, "--source-ref", help="Source reference"),
        trust_score: float = typer.Option(0.0, "--trust-score", help="Reliability score"),
        freshness_score: float = typer.Option(0.5, "--freshness-score", help="Freshness score"),
        relevance_score: float = typer.Option(0.5, "--relevance-score", help="Relevance score"),
        why_it_matters: Optional[str] = typer.Option(None, "--why", help="Why this intake matters"),
        open_question: Optional[list[str]] = typer.Option(
            None, "--open-question", help="Open question to carry into Manan"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Capture Shravan intake with source authority, provenance, and questions."""
        try:
            file_text = _read_optional_file(file)
        except FileNotFoundError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        capture = None
        if capture_id:
            capture = get_capture_store().get(capture_id)
            if capture is None:
                console.print(f"[red]No capture found for:[/red] {capture_id}")
                raise typer.Exit(1)

        raw_content = content or file_text or (capture.raw_text if capture else None)
        if raw_content is None or not raw_content.strip():
            console.print("[red]Provide inline content, --file, or --capture-id with text.[/red]")
            raise typer.Exit(1)

        source_title = title or (capture.title_hint if capture else None)
        if source_title is None and file is not None:
            source_title = file.stem
        if source_title is None:
            source_title = raw_content.strip().splitlines()[0][:80] or "Untitled source"

        record = build_shravan_record(
            raw_content=raw_content,
            source_type=(capture.source_type.value if capture else source_type),
            source_title=source_title,
            authority_level=authority,
            source_lineage=lineage,
            source_ref=source_ref
            or (capture.source_ref if capture else str(file) if file else None),
            capture_id=capture_id,
            trust_score=trust_score if capture is None else max(trust_score, capture.trust_score),
            freshness_score=freshness_score,
            relevance_score=relevance_score,
            why_it_matters=why_it_matters,
            open_questions=open_question,
        )
        store = _assimilation_store()
        stored = store.save_shravan(record)
        maturity = score_knowledge_maturity(stored)
        payload = {
            "record": stored.model_dump(mode="json"),
            "intake": intake_sections(stored),
            "knowledge_maturity": maturity.model_dump(mode="json"),
            "next_stage": "manan",
        }
        if json_out:
            _emit_json(payload)
            return
        console.print(f"[bold]Shravan intake[/bold] {stored.shravan_id}")
        console.print(f"1. What was heard/read: {stored.initial_summary}")
        console.print(f"2. Source: {stored.source.title} ({stored.source.authority_level.value})")
        console.print(f"3. Core teaching: {stored.initial_summary}")
        console.print("4. What is unclear:")
        for question in stored.open_questions:
            console.print(f"   - {question}")
        console.print(f"5. Needs contemplation: {stored.open_questions[0]}")
        console.print(f"6. Practical application: {stored.why_it_matters}")
        console.print(f"[dim]Next: sb knowledge manan reflect {stored.shravan_id}[/dim]")

    @manan_app.command("reflect")
    def manan_reflect(
        id_or_capture_id: str = typer.Argument(..., help="Shravan id or linked capture id"),
        question: Optional[list[str]] = typer.Option(
            None, "--question", help="Additional question to resolve"
        ),
        connect: Optional[list[str]] = typer.Option(
            None, "--connect", help="Existing memory, project, or concept connection"
        ),
        counterpoint: Optional[list[str]] = typer.Option(
            None, "--counterpoint", help="Counterpoint to include"
        ),
        resolved: Optional[str] = typer.Option(
            None, "--resolved", help="Resolved understanding override"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Reflect on Shravan intake before it can mature into practice."""
        store = _assimilation_store()
        shravan = store.get_shravan(id_or_capture_id)
        if shravan is None:
            console.print(f"[red]No Shravan intake found for:[/red] {id_or_capture_id}")
            raise typer.Exit(1)
        record = build_manan_record(
            shravan,
            extra_questions=question,
            connections=connect,
            counterpoints=counterpoint,
            resolved_understanding=resolved,
        )
        stored = store.save_manan(record)
        payload = {
            "record": stored.model_dump(mode="json"),
            "reflection": reflection_sections(stored),
            "knowledge_maturity": _maturity_payload(store, shravan.shravan_id),
            "next_stage": "nididhyasan",
        }
        if json_out:
            _emit_json(payload)
            return
        console.print(f"[bold]Manan reflection[/bold] {stored.manan_id}")
        console.print(f"Core idea: {payload['reflection']['core_idea']}")
        console.print(f"Why it matters: {stored.resolved_understanding}")
        console.print("Questions:")
        for item in stored.questions:
            console.print(f"  - {item}")
        console.print("Contradictions:")
        for item in stored.counterpoints:
            console.print(f"  - {item}")
        console.print("Connection to existing memory:")
        for item in stored.connections:
            console.print(f"  - {item}")
        console.print("Possible implementation:")
        for item in stored.principles:
            console.print(f"  - {item}")
        console.print(f"[dim]Next: sb knowledge nididhyasan implement {stored.manan_id}[/dim]")

    @nididhyasan_app.command("implement")
    def nididhyasan_implement(
        manan_id: str = typer.Argument(..., help="Manan reflection id"),
        implementation_type: ImplementationType = typer.Option(
            ImplementationType.PRINCIPLE, "--type", help="Implementation type"
        ),
        title: Optional[str] = typer.Option(None, "--title", "-t", help="Action title"),
        owner: str = typer.Option("user", "--owner", help="Action owner"),
        frequency: str = typer.Option("weekly", "--frequency", help="Practice cadence"),
        review_prompt: Optional[str] = typer.Option(
            None, "--review-prompt", help="Review prompt for the practice loop"
        ),
        success_metric: Optional[str] = typer.Option(
            None, "--success-metric", help="How to know this worked"
        ),
        status: str = typer.Option("planned", "--status", help="Initial action status"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Convert Manan reflection into a practice loop or action rule."""
        store = _assimilation_store()
        manan = store.get_manan(manan_id)
        if manan is None:
            console.print(f"[red]No Manan reflection found for:[/red] {manan_id}")
            raise typer.Exit(1)
        record = build_nididhyasan_record(
            manan,
            implementation_type=implementation_type,
            title=title,
            owner=owner,
            frequency=frequency,
            review_prompt=review_prompt,
            success_metric=success_metric,
            status=status,
        )
        stored = store.save_nididhyasan(record)
        shravan = store.get_shravan(manan.linked_shravan_id)
        maturity = _maturity_payload(store, shravan.shravan_id) if shravan is not None else {}
        payload = {
            "record": stored.model_dump(mode="json"),
            "implementation": implementation_sections(stored),
            "knowledge_maturity": maturity,
            "next_stage": "lived_memory",
        }
        if json_out:
            _emit_json(payload)
            return
        console.print(f"[bold]Nididhyasan implementation[/bold] {stored.nididhyasan_id}")
        console.print(f"1. What should change: {payload['implementation']['what_should_change']}")
        console.print(f"2. Type: {stored.implementation_type.value}")
        console.print(f"3. Practice: {stored.practice_loop.get('review_prompt')}")
        console.print(f"4. Success metric: {stored.practice_loop.get('success_metric')}")
        console.print(f"5. Review: {stored.practice_loop.get('frequency')}")

    @app.command("status")
    def knowledge_status(
        limit: int = typer.Option(10, "--limit", "-n", help="Number of recent items"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show knowledge assimilation counts and maturity states."""
        store = _assimilation_store()
        summary = store.status_summary()
        recent = []
        for record in store.list_shravan(limit=limit):
            recent.append(
                {
                    "shravan_id": record.shravan_id,
                    "title": record.source.title,
                    "source_type": record.source.type,
                    "maturity": _maturity_payload(store, record.shravan_id),
                }
            )
        payload = {**summary, "recent": recent}
        if json_out:
            _emit_json(payload)
            return
        counts = payload["counts"]
        console.print("[bold]Knowledge assimilation[/bold]")
        console.print(
            f"- shravan: {counts['shravan']}  manan: {counts['manan']}  "
            f"nididhyasan: {counts['nididhyasan']}"
        )
        console.print(f"- needs manan: {len(payload['needs_manan'])}")
        console.print(f"- needs nididhyasan: {len(payload['needs_nididhyasan'])}")
        for item in recent:
            maturity = item["maturity"]
            console.print(
                f"[dim]{item['shravan_id']}[/dim] {item['title']} "
                f"-> {maturity.get('overall_state', 'unknown')}"
            )

    @app.command("review")
    def knowledge_review(
        weekly: bool = typer.Option(False, "--weekly", help="Render weekly review prompts"),
        limit: int = typer.Option(10, "--limit", "-n", help="Maximum records per bucket"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Review captured knowledge that has not yet become reflected or practiced."""
        store = _assimilation_store()
        summary = store.status_summary()
        needs_manan = summary["needs_manan"][:limit]
        needs_nididhyasan = summary["needs_nididhyasan"][:limit]
        payload = {
            "weekly": weekly,
            "review_prompt": "Which captured ideas became real behavior, design, or execution?",
            "needs_manan": needs_manan,
            "needs_nididhyasan": needs_nididhyasan,
            "suggested_commands": [
                *(f"sb knowledge manan reflect {item}" for item in needs_manan[:3]),
                *(f"sb knowledge nididhyasan implement {item}" for item in needs_nididhyasan[:3]),
            ],
        }
        if json_out:
            _emit_json(payload)
            return
        console.print("[bold]Knowledge review[/bold]")
        console.print(payload["review_prompt"])
        if needs_manan:
            console.print("Needs Manan:")
            for item in needs_manan:
                console.print(f"  - {item}")
        if needs_nididhyasan:
            console.print("Needs Nididhyasan:")
            for item in needs_nididhyasan:
                console.print(f"  - {item}")
        if not needs_manan and not needs_nididhyasan:
            console.print("[green]No pending assimilation steps found.[/green]")

    @app.command("inspect")
    def knowledge_inspect(
        id_or_query: str = typer.Argument(..., help="Knowledge id or query string"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Inspect promoted facts, workflows, decisions, and open loops with provenance."""
        settings = _ensure_initialized()
        knowledge_db_path = resolve_db_path(settings.paths.db_path, StateDatabase.KNOWLEDGE)
        fact_repo = FactRepository(knowledge_db_path)
        workflow_repo = WorkflowRepository(knowledge_db_path)
        evidence_repo = EvidenceRepository(knowledge_db_path)
        artifact_store = get_artifact_store()
        decision_catalog = DecisionCatalog(knowledge_db_path)

        payload: dict[str, object] = {"query": id_or_query}
        fact = fact_repo.get(id_or_query)
        workflow = workflow_repo.get(id_or_query)
        if fact is not None:
            payload["type"] = "fact"
            payload["record"] = fact.model_dump(mode="json")
            payload["evidence"] = [
                row.model_dump(mode="json")
                for row in evidence_repo.list_for_target("fact", fact.fact_id)
            ]
        elif workflow is not None:
            payload["type"] = "workflow"
            payload["record"] = workflow.model_dump(mode="json")
            payload["evidence"] = [
                row.model_dump(mode="json")
                for row in evidence_repo.list_for_target("workflow", workflow.workflow_id)
            ]
        elif id_or_query.startswith("loop_"):
            loops = artifact_store.list_open_loops(limit=100)
            loop = next((item for item in loops if item.open_loop_id == id_or_query), None)
            if loop is not None:
                payload["type"] = "open_loop"
                payload["record"] = loop.model_dump(mode="json")
                payload["evidence"] = [
                    row.model_dump(mode="json")
                    for row in evidence_repo.list_for_target("open_loop", loop.open_loop_id)
                ]
        elif id_or_query.startswith("dec_"):
            decisions = decision_catalog.list(limit=500)
            record = next(
                (item for item in decisions if item.get("decision_id") == id_or_query), None
            )
            if record is not None:
                payload["type"] = "decision"
                payload["record"] = record
                payload["evidence"] = [
                    row.model_dump(mode="json")
                    for row in evidence_repo.list_for_target("decision", id_or_query)
                ]
        else:
            payload["type"] = "search"
            facts = fact_repo.search(id_or_query, limit=5)
            workflows = workflow_repo.search(id_or_query, limit=5)
            payload["facts"] = [
                {
                    **row.model_dump(mode="json"),
                    "evidence_count": len(evidence_repo.list_for_target("fact", row.fact_id)),
                }
                for row in facts
            ]
            payload["workflows"] = [
                {
                    **row.model_dump(mode="json"),
                    "evidence_count": len(
                        evidence_repo.list_for_target("workflow", row.workflow_id)
                    ),
                }
                for row in workflows
            ]
            loops = artifact_store.list_open_loops(limit=50)
            query_tokens = {token for token in id_or_query.lower().split() if len(token) > 2}
            payload["open_loops"] = [
                {
                    **item.model_dump(mode="json"),
                    "evidence_count": len(
                        evidence_repo.list_for_target("open_loop", item.open_loop_id)
                    ),
                }
                for item in loops
                if not query_tokens
                or any(token in f"{item.title} {item.body}".lower() for token in query_tokens)
            ][:5]
            payload["decisions"] = []
            for record in decision_catalog.list(limit=100):
                hay = " ".join(
                    [
                        str(record.get("title") or ""),
                        str(record.get("rationale") or ""),
                        str(record.get("source_path") or ""),
                    ]
                ).lower()
                if not query_tokens or any(token in hay for token in query_tokens):
                    payload["decisions"].append(
                        {
                            **record,
                            "evidence_count": len(
                                evidence_repo.list_for_target(
                                    "decision", str(record.get("decision_id") or "")
                                )
                            ),
                        }
                    )
                if len(payload["decisions"]) >= 5:
                    break
            payload["summary"] = {
                "fact_count": len(payload["facts"]),
                "workflow_count": len(payload["workflows"]),
                "open_loop_count": len(payload["open_loops"]),
                "decision_count": len(payload["decisions"]),
            }

        if json_out:
            _emit_json(payload)
            return
        if payload.get("type") == "search":
            console.print(f"[bold]Knowledge search:[/bold] {id_or_query}")
            summary = payload.get("summary", {})
            console.print(f"- facts: {summary.get('fact_count', len(payload.get('facts', [])))}")
            console.print(
                f"- workflows: {summary.get('workflow_count', len(payload.get('workflows', [])))}"
            )
            console.print(
                f"- open_loops: {summary.get('open_loop_count', len(payload.get('open_loops', [])))}"  # noqa: E501
            )
            console.print(
                f"- decisions: {summary.get('decision_count', len(payload.get('decisions', [])))}"
            )
            top_fact = next(iter(payload.get("facts", [])), None)
            if top_fact is not None:
                console.print(
                    f"[dim]top fact[/dim] {top_fact['fact_id']} "
                    f"(evidence={top_fact.get('evidence_count', 0)})"
                )
            top_workflow = next(iter(payload.get("workflows", [])), None)
            if top_workflow is not None:
                console.print(
                    f"[dim]top workflow[/dim] {top_workflow['workflow_id']} "
                    f"(evidence={top_workflow.get('evidence_count', 0)})"
                )
            return
        if "record" not in payload:
            console.print(f"[yellow]No promoted knowledge found for:[/yellow] {id_or_query}")
            raise typer.Exit(1)
        console.print(f"[bold]{payload['type']}[/bold]")
        console.print(json.dumps(payload["record"], indent=2, default=str))
        evidence = payload.get("evidence", [])
        if evidence:
            console.print(f"[dim]evidence links: {len(evidence)}[/dim]")
