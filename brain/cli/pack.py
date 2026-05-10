"""Pack and export-pack commands."""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional

import typer
from rich.json import JSON

from brain.config import get_settings
from brain.context import CodifiedContextService, ContextDriftDetector
from brain.context_packs import (
    ContextPackService,
    CompilerRequest,
    build_compiler_from_registry,
    legacy_context_pack_from_v2,
    load_active_policy_bundles,
)
from brain.policies import GuardrailPolicy, PolicyBundleEvaluator
from brain.adapters import AdapterRegistry
from brain.cli._factory import (
    console,
    get_event_log,
    get_memory_retriever,
    get_retriever,
    get_vector_store,
    get_file_hash_store,
    get_graph_store,
    get_decision_catalog,
)
from brain.cli._helpers import _context_pack_to_markdown


def _memory_preferences(memory_context: Any | None) -> list[str]:
    if memory_context is None:
        return []
    memory_prefs: list[str] = []
    for item in memory_context.items:
        category = getattr(item, "category", "")
        memory_type = getattr(item, "memory_type", "")
        content = getattr(item, "content", "")
        if not content:
            continue
        if category in {"preference", "habit"} or memory_type == "preference_signal":
            memory_prefs.append(str(content))
    return list(dict.fromkeys(memory_prefs))


def _run_codified_drift_preflight(
    *,
    strict: bool,
    retriever: Any,
) -> None:
    settings = get_settings()
    if not settings.codified_context.enabled or not settings.codified_context.drift_check_enabled:
        return

    strict_mode = strict or settings.codified_context.drift_strict
    event_log = get_event_log()
    service = CodifiedContextService(
        registry_path=settings.codified_context.registry_path,
        retriever=retriever,
        workspace_root=Path.cwd(),
    )
    detector = ContextDriftDetector(
        codified_context=service,
        event_log=event_log,
        workspace_root=Path.cwd(),
    )
    report = detector.detect(base_ref=settings.codified_context.drift_base_ref, strict=strict_mode)
    if not report.stale_subsystems:
        return

    stale_ids = ", ".join(item.subsystem_id for item in report.stale_subsystems)
    console.print(f"[yellow]Codified context drift warning:[/yellow] {stale_ids}")
    if strict_mode:
        console.print("[red]Strict mode enabled. Fix subsystem specs before continuing.[/red]")
        raise typer.Exit(1)


def register(app: typer.Typer) -> None:
    @app.command()
    def pack(
        intent: str = typer.Argument(..., help="Intent or question for the context pack"),
        top_k: int = typer.Option(None, "--top-k", "-k", help="Number of relevant facts"),
        json_out: bool = typer.Option(False, "--json", help="Render pack as JSON"),
        md_out: bool = typer.Option(False, "--md", help="Render pack as Markdown"),
        compiled: bool = typer.Option(
            False,
            "--compiled",
            help="Emit compiled runtime envelope (prompt + manifests + controls)",
        ),
        web: Literal["off", "auto", "on"] = typer.Option(
            "off", "--web", help="Web mode hint for pack controls"
        ),
        strict: bool = typer.Option(
            False,
            "--strict",
            help="Treat codified-context drift warnings as blocking errors",
        ),
        output: Optional[Path] = typer.Option(
            None, "--output", "-o", help="Output file (default: stdout)"
        ),
    ):
        """Generate a versioned Context Pack for the given intent."""
        settings = get_settings()
        if top_k is None:
            top_k = settings.retrieval.top_k

        retriever = get_retriever()
        memory_retriever = get_memory_retriever()
        event_log = get_event_log()
        _run_codified_drift_preflight(strict=strict, retriever=retriever)
        pack_service = ContextPackService(
            db_path=settings.paths.db_path,
            state_dir=settings.paths.state_dir,
            vault_path=settings.paths.vault,
            retriever=retriever,
            event_log=event_log,
        )

        with console.status("[bold green]Building context pack..."):
            context_pack = pack_service.build(intent=intent, top_k=top_k, web_mode=web)
            if memory_retriever is not None:
                try:
                    memory_context = memory_retriever.retrieve_for_context(
                        intent,
                        session_id="cli:pack",
                        top_k=12,
                    )
                    memory_prefs = _memory_preferences(memory_context)
                    if memory_prefs:
                        context_pack.preferences = list(
                            dict.fromkeys(context_pack.preferences + memory_prefs)
                        )
                except Exception:
                    pass
        output_json = context_pack.to_json(indent=2)
        compiled_payload: dict[str, Any] | None = None

        if compiled:
            policy = GuardrailPolicy()
            registry = AdapterRegistry(
                vault_path=settings.paths.vault,
                retriever=retriever,
                graph_store=get_graph_store(),
                decision_catalog=get_decision_catalog(),
                vector_store=get_vector_store(),
                file_hash_store=get_file_hash_store(),
                event_log=event_log,
            )
            bundles = load_active_policy_bundles(settings.paths.db_path)
            bundle_eval = PolicyBundleEvaluator(bundles=bundles) if bundles else None
            compiler = build_compiler_from_registry(
                policy=policy,
                registry=registry,
                bundle_evaluator=bundle_eval,
            )
            request_hash = hashlib.sha1(
                f"{intent}:{datetime.now(timezone.utc).isoformat()}".encode("utf-8")
            ).hexdigest()[:12]
            envelope = compiler.compile(
                context_pack,
                CompilerRequest(
                    request_id=f"req_{request_hash}",
                    raw_user_message=intent,
                    channel="chat",
                    session_id=None,
                    recent_events=[],
                    token_budget_total=settings.context.max_tokens,
                ),
            )
            compiled_payload = envelope.model_dump(mode="json")
            output_json = json.dumps(compiled_payload, ensure_ascii=True, indent=2)
            event_log.log_event(
                event_type="context_pack.compiled",
                actor="agent",
                inputs={"intent": intent, "pack_id": context_pack.pack_id},
                outputs={
                    "context_blocks": len(envelope.compiled_prompt.context_blocks),
                    "policy_manifest_count": len(envelope.manifests.policy_manifest),
                    "tool_manifest_count": len(envelope.manifests.tool_manifest),
                },
                status="completed",
            )

        render_md = md_out and not json_out
        if not json_out and not md_out:
            # Backward compatible default.
            render_md = False
        if compiled and render_md:
            render_md = False

        if output:
            if render_md:
                output.write_text(_context_pack_to_markdown(context_pack), encoding="utf-8")
            else:
                output.write_text(output_json, encoding="utf-8")
            console.print(f"[green]Context pack written to:[/green] {output}")
        else:
            if render_md:
                console.print(_context_pack_to_markdown(context_pack), markup=False)
            else:
                console.print(JSON(output_json))

        # Log the action
        event_log.log_action(
            action_type="pack",
            description=f"Generated context pack for: {intent}",
            input_data={
                "intent": intent,
                "top_k": top_k,
                "web": web,
                "compiled": compiled,
                "strict": strict,
            },
            output_data={
                "fact_count": len(context_pack.relevant_facts),
                "compiled_context_blocks": (
                    len(
                        (compiled_payload or {})
                        .get("compiled_prompt", {})
                        .get("context_blocks", [])
                    )
                    if compiled_payload
                    else 0
                ),
            },
        )
        if not json_out:
            console.print('[dim]Next: sb tasks plan "<goal>" to break it into steps[/dim]')

    @app.command("export-pack")
    def export_pack(
        intent: str = typer.Argument(..., help="Intent or question for the context pack"),
        format: str = typer.Option(
            "json",
            "--format",
            "-f",
            help="Output format for the compatibility pack view: json or md",
        ),
        output: Optional[Path] = typer.Option(
            None, "--output", "-o", help="Output file (default: stdout)"
        ),
        top_k: int = typer.Option(None, "--top-k", "-k", help="Number of relevant facts"),
    ):
        """Export the compatibility Context Pack view in JSON or Markdown format."""
        settings = get_settings()
        if top_k is None:
            top_k = settings.retrieval.top_k

        retriever = get_retriever()
        memory_retriever = get_memory_retriever()
        event_log = get_event_log()
        pack_service = ContextPackService(
            db_path=settings.paths.db_path,
            state_dir=settings.paths.state_dir,
            vault_path=settings.paths.vault,
            retriever=retriever,
            event_log=event_log,
        )

        with console.status("[bold green]Building context pack..."):
            memory_context = None
            if memory_retriever is not None:
                try:
                    memory_context = memory_retriever.retrieve_for_context(
                        intent,
                        session_id="cli:export-pack",
                        top_k=12,
                    )
                except Exception:
                    memory_context = None
            context_pack_v2 = pack_service.build(
                intent=intent,
                top_k=top_k,
                persist=False,
                include_plan=False,
            )
            memory_prefs = _memory_preferences(memory_context)
            if memory_prefs:
                context_pack_v2.preferences = list(
                    dict.fromkeys(context_pack_v2.preferences + memory_prefs)
                )
            context_pack = legacy_context_pack_from_v2(context_pack_v2)

        if format.lower() == "json":
            output_content = context_pack.to_json(indent=2)
        elif format.lower() == "md":
            # Generate markdown format
            lines = [
                f"# Context Pack: {intent}",
                "",
                "## Relevant Facts",
                "",
            ]
            for i, fact in enumerate(context_pack.relevant_facts, 1):
                score_pct = fact.relevance_score * 100
                lines.append(f"### {i}. [{fact.source_anchor}] ({score_pct:.0f}%)")
                lines.append("")
                lines.append(fact.content)
                lines.append("")

            if context_pack.prior_decisions:
                lines.append("## Prior Decisions")
                lines.append("")
                for decision in context_pack.prior_decisions:
                    lines.append(f"- {decision}")
                lines.append("")

            if context_pack.open_loops:
                lines.append("## Open Loops")
                lines.append("")
                for loop in context_pack.open_loops:
                    lines.append(f"- {loop}")
                lines.append("")

            if context_pack.constraints:
                lines.append("## Constraints")
                lines.append("")
                for c in context_pack.constraints:
                    lines.append(f"- {c}")
                lines.append("")

            if context_pack.allowed_actions:
                lines.append("## Allowed Actions")
                lines.append("")
                for action in context_pack.allowed_actions:
                    lines.append(f"- {action}")
                lines.append("")

            output_content = "\n".join(lines)
        else:
            console.print(f"[red]Unknown format:[/red] {format}. Use 'json' or 'md'.")
            raise typer.Exit(1)

        if output:
            output.write_text(output_content)
            console.print(f"[green]Context pack written to:[/green] {output}")
        else:
            if format.lower() == "json":
                console.print(JSON(output_content))
            else:
                # Print markdown without Rich markup interpretation
                console.print(output_content, markup=False)

        # Log the action
        event_log.log_action(
            action_type="export-pack",
            description=f"Exported context pack for: {intent}",
            input_data={"intent": intent, "top_k": top_k, "format": format},
            output_data={"fact_count": len(context_pack.relevant_facts)},
        )
