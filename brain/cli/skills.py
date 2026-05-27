"""Skill discovery and lifecycle commands."""

import hashlib
import json
import re
import shutil
import zipfile
from pathlib import Path
from typing import Any, Optional

import typer
import yaml
from rich.json import JSON
from rich.panel import Panel
from rich.table import Table

from brain.cli._factory import _ensure_initialized, console
from brain.registry.agents_skills import (
    build_skill_registry_payload,
    build_skill_registry_payload_for_roots,
)
from brain.skills import discover_skills, resolve_skill_roots
from brain.skills.antahkarana_bridge import record_skill_gate_to_antahkarana_db
from brain.skills.creator import SkillScaffoldSpec, build_skill_scaffold
from brain.skills.evidence import build_skill_edit_proposal, load_skill_evidence
from brain.skills.loader import load_skill_body, scan_skill_roots
from brain.skills.optimizer_plan import build_skill_optimization_plan
from brain.skills.optimizer_run import (
    default_optimizer_run_dir,
    initialize_skill_optimizer_run,
    next_optimizer_candidate_path,
    next_optimizer_proposal_path,
    record_candidate_in_optimizer_run_file,
    record_edit_proposal_in_optimizer_run_file,
    record_gate_in_optimizer_run_file,
    resolve_optimizer_state_path,
    summarize_optimizer_run_state,
)
from brain.skills.patching import apply_skill_edits, load_skill_edits
from brain.skills.reference_docs import DEFAULT_SKILLS_REFERENCE, write_skills_reference
from brain.skills.selection_gate import (
    build_rejected_edit_buffer_entry,
    evaluate_selection_gate,
)
from brain.skills.validator import SkillValidationSeverity, validate_skill_folder


def register(skills_app: typer.Typer) -> None:
    @skills_app.command("registry-refresh")
    def skills_registry_refresh(
        path: Optional[list[Path]] = typer.Option(
            None,
            "--path",
            help="Skill root directory (repeatable). Defaults to configured skill roots",
        ),
        include_codex_home: bool = typer.Option(
            False, "--include-codex-home/--no-include-codex-home"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Refresh skill discovery and persist the current manifest set."""
        settings = _ensure_initialized()
        roots = resolve_skill_roots(
            path or list(settings.skills.roots),
            include_codex_home=include_codex_home or settings.skills.include_codex_home,
        )
        payload = build_skill_registry_payload_for_roots(settings, roots=roots, cwd=Path.cwd())
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[green]Skill registry refreshed:[/green] {payload.get('count', 0)} skills "
            f"across {len(payload.get('roots', []))} roots"
        )

    @skills_app.command("registry-export")
    def skills_registry_export(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Export the current skill registry payload."""
        settings = _ensure_initialized()
        payload = build_skill_registry_payload(settings, cwd=Path.cwd())
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON(json.dumps(payload, indent=2)))

    @skills_app.command("docs-write")
    def skills_docs_write(
        path: Optional[list[Path]] = typer.Option(
            None,
            "--path",
            help="Skill root directory (repeatable). Defaults to configured skill roots",
        ),
        output: Path = typer.Option(
            DEFAULT_SKILLS_REFERENCE,
            "--output",
            help="Markdown file to write",
        ),
        include_codex_home: bool = typer.Option(
            False,
            "--include-codex-home/--no-include-codex-home",
            help="Also scan $CODEX_HOME/skills if configured",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Generate docs/reference/skills.md from SKILL.md frontmatter."""
        settings = _ensure_initialized()
        roots = resolve_skill_roots(
            path or list(settings.skills.roots),
            include_codex_home=include_codex_home or settings.skills.include_codex_home,
        )
        out = write_skills_reference(roots, output=output)
        payload = {
            "output": str(out),
            "roots": [str(root) for root in roots],
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Wrote skills reference:[/green] {out}")

    @skills_app.command("list")
    def skills_list(
        path: Optional[list[Path]] = typer.Option(
            None,
            "--path",
            help="Skill root directory (repeatable). Defaults to ./skills",
        ),
        include_codex_home: bool = typer.Option(
            False,
            "--include-codex-home/--no-include-codex-home",
            help="Also scan $CODEX_HOME/skills if set",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Discover local skill packs from skill roots."""
        deduped_roots = resolve_skill_roots(path, include_codex_home=include_codex_home)

        records = discover_skills(deduped_roots)

        payload = {
            "roots": [str(p) for p in deduped_roots],
            "count": len(records),
            "skills": [record.to_dict() for record in records],
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        console.print("[bold]Skill roots:[/bold]")
        for root in deduped_roots:
            exists_note = "" if root.exists() else " (missing)"
            console.print(f"- {root}{exists_note}")

        if not records:
            console.print("[dim]No skills found.[/dim]")
            return

        table = Table(title="Discovered Skills")
        table.add_column("Name", style="cyan")
        table.add_column("Source", style="magenta")
        table.add_column("Valid", style="green")
        table.add_column("Description", style="white")
        for record in records:
            table.add_row(
                record.name,
                str(record.source_dir),
                "yes" if record.valid else "no",
                (record.description or "")[:100],
            )
        console.print(table)

        invalid = [record for record in records if not record.valid]
        if invalid:
            err_table = Table(title="Skill Parse Errors")
            err_table.add_column("Name", style="cyan")
            err_table.add_column("Errors", style="red")
            for record in invalid:
                err_table.add_row(record.name, "; ".join(record.errors))
            console.print(err_table)

    @skills_app.command("validate")
    def skills_validate(
        path: Optional[list[Path]] = typer.Option(
            None,
            "--path",
            help="Skill root directory (repeatable). Defaults to ./skills",
        ),
        strict: bool = typer.Option(False, "--strict", help="Enable strict validation rules"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Validate skill folders against SKILL.md spec rules."""
        roots = resolve_skill_roots(path)
        all_results: list[dict] = []
        total_errors = 0
        total_warnings = 0

        for root in roots:
            root = root.expanduser().resolve()
            if not root.is_dir():
                continue
            for child in sorted(root.iterdir()):
                if not child.is_dir():
                    continue
                skill_md = child / "SKILL.md"
                skill_yaml = child / "skill.yaml"
                if not skill_md.exists() and not skill_yaml.exists():
                    continue

                errors = validate_skill_folder(child, strict=strict)
                err_list = [str(e) for e in errors if e.severity == SkillValidationSeverity.ERROR]
                warn_list = [
                    str(e) for e in errors if e.severity == SkillValidationSeverity.WARNING
                ]
                total_errors += len(err_list)
                total_warnings += len(warn_list)
                all_results.append(
                    {
                        "folder": str(child),
                        "valid": len(err_list) == 0,
                        "errors": err_list,
                        "warnings": warn_list,
                    }
                )

        if json_out:
            typer.echo(
                json.dumps(
                    {
                        "results": all_results,
                        "total_errors": total_errors,
                        "total_warnings": total_warnings,
                    },
                    indent=2,
                )
            )
            raise typer.Exit(1 if total_errors > 0 else 0)

        if not all_results:
            console.print("[dim]No skill folders found to validate.[/dim]")
            return

        for result in all_results:
            status = "[green]PASS[/green]" if result["valid"] else "[red]FAIL[/red]"
            console.print(f"  {status}  {result['folder']}")
            for err in result["errors"]:
                console.print(f"        [red]{err}[/red]")
            for warn in result["warnings"]:
                console.print(f"        [yellow]{warn}[/yellow]")

        console.print()
        console.print(
            f"[bold]Summary:[/bold] {total_errors} error(s), {total_warnings} warning(s) "
            f"across {len(all_results)} skill(s)"
        )
        if total_errors > 0:
            raise typer.Exit(1)

    @skills_app.command("show")
    def skills_show(
        skill_name: str = typer.Argument(..., help="Name of the skill to show"),
        path: Optional[list[Path]] = typer.Option(
            None,
            "--path",
            help="Skill root directory (repeatable)",
        ),
        meta_only: bool = typer.Option(False, "--meta-only", help="Show frontmatter only"),
        full: bool = typer.Option(False, "--full", help="Show full SKILL.md content"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Show details for a specific skill."""
        roots = resolve_skill_roots(path)
        manifests = scan_skill_roots(roots)
        match = next((m for m in manifests if m.name == skill_name), None)
        if match is None:
            console.print(f"[red]Skill '{skill_name}' not found.[/red]")
            raise typer.Exit(1)

        if json_out:
            payload: dict = {
                "name": match.name,
                "description": match.description,
                "path": str(match.path),
                "content_hash": match.content_hash,
                "frontmatter": match.frontmatter.model_dump(),
            }
            if not meta_only:
                loaded = load_skill_body(match)
                payload["body"] = loaded.body
                payload["linked_files"] = dict(loaded.linked_files)
            typer.echo(json.dumps(payload, indent=2))
            return

        console.print(
            Panel(
                f"[bold]{match.name}[/bold]\n{match.description}\n\n"
                f"Path: {match.path}\nHash: {match.content_hash}",
                title="Skill Metadata",
            )
        )
        if meta_only:
            fm_data = match.frontmatter.model_dump()
            console.print_json(json.dumps(fm_data, indent=2))
            return
        if full or not meta_only:
            loaded = load_skill_body(match)
            if loaded.body:
                console.print(Panel(loaded.body, title="SKILL.md Body"))
            for rel_path, content in sorted(loaded.linked_files.items()):
                console.print(Panel(content, title=f"Linked File: {rel_path}"))

    @skills_app.command("run")
    def skills_run(
        skill_name: str = typer.Argument(..., help="Name of the skill to run"),
        task: str = typer.Argument(..., help="Task text to pair with the skill"),
        path: Optional[list[Path]] = typer.Option(
            None,
            "--path",
            help="Skill root directory (repeatable)",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Prepare a skill-scoped agent prompt package for a task."""
        roots = resolve_skill_roots(path)
        manifests = scan_skill_roots(roots)
        match = next((m for m in manifests if m.name == skill_name), None)
        if match is None:
            console.print(f"[red]Skill '{skill_name}' not found.[/red]")
            raise typer.Exit(1)
        loaded = load_skill_body(match)
        prompt = (
            f"Use the `{match.name}` skill for this task.\n\n"
            f"Skill description:\n{match.description}\n\n"
            f"Skill instructions:\n{loaded.body.strip()}\n\n"
            f"Task:\n{task.strip()}\n"
        )
        payload = {
            "status": "prepared",
            "skill": {
                "name": match.name,
                "description": match.description,
                "path": str(match.path),
                "content_hash": match.content_hash,
                "frontmatter": match.frontmatter.model_dump(mode="json"),
            },
            "task": task,
            "prompt": prompt,
            "linked_files": dict(loaded.linked_files),
        }
        _ensure_initialized()
        from brain.cli._factory import get_event_log

        get_event_log().log_event(
            event_type="skills.run.prepare",
            actor="user",
            inputs={"skill": match.name, "task": task},
            outputs={"status": "prepared", "content_hash": match.content_hash},
            status="completed",
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            Panel(
                prompt,
                title=f"Skill Run Package: {match.name}",
            )
        )

    @skills_app.command("optimize-plan")
    def skills_optimize_plan(
        skill_name: str = typer.Argument(..., help="Name of the skill to optimize"),
        path: Optional[list[Path]] = typer.Option(
            None,
            "--path",
            help="Skill root directory (repeatable)",
        ),
        objective: Optional[str] = typer.Option(
            None,
            "--objective",
            help="Optimization objective for this skill",
        ),
        evidence: Optional[list[Path]] = typer.Option(
            None,
            "--evidence",
            help="Scored rollout, replay, or benchmark evidence file (repeatable)",
        ),
        output: Optional[Path] = typer.Option(
            None,
            "--output",
            help="Optional JSON or YAML plan file to write",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Draft a validation-gated skill optimization plan."""
        roots = resolve_skill_roots(path)
        manifests = scan_skill_roots(roots)
        match = next((m for m in manifests if m.name == skill_name), None)
        if match is None:
            console.print(f"[red]Skill '{skill_name}' not found.[/red]")
            raise typer.Exit(1)

        plan = build_skill_optimization_plan(
            match,
            skill_root=match.path.parent,
            objective=objective,
            evidence_paths=evidence or [],
        )
        if output is not None:
            _write_optimization_plan(plan, output)

        if json_out:
            typer.echo(json.dumps(plan, indent=2))
            return

        console.print(
            Panel(
                f"[bold]{plan['skill']['name']}[/bold]\n"
                f"{plan['objective']}\n\n"
                f"Gate: {plan['optimizer_contract']['validation_gate']['policy']}\n"
                f"Edit budget: {plan['default_loop']['edit_budget']['initial']} -> "
                f"{plan['default_loop']['edit_budget']['floor']} "
                f"({plan['default_loop']['edit_budget']['schedule']})",
                title="Skill Optimization Plan",
            )
        )
        stage_table = Table(title="Optimization Stages")
        stage_table.add_column("Stage", style="cyan")
        stage_table.add_column("Purpose", style="white")
        for stage in plan["stages"]:
            stage_table.add_row(stage["name"], stage["purpose"])
        console.print(stage_table)
        if plan["warnings"]:
            console.print("[yellow]Warnings:[/yellow]")
            for warning in plan["warnings"]:
                console.print(f"  - {warning}")
        if output is not None:
            console.print(f"[green]Wrote optimization plan:[/green] {output}")

    @skills_app.command("optimize-start")
    def skills_optimize_start(
        skill_name: str = typer.Argument(..., help="Name of the skill to optimize"),
        path: Optional[list[Path]] = typer.Option(
            None,
            "--path",
            help="Skill root directory (repeatable)",
        ),
        objective: Optional[str] = typer.Option(
            None,
            "--objective",
            help="Optimization objective for this skill",
        ),
        evidence: Optional[list[Path]] = typer.Option(
            None,
            "--evidence",
            help="Scored rollout, replay, or benchmark evidence file (repeatable)",
        ),
        run_dir: Optional[Path] = typer.Option(
            None,
            "--run-dir",
            help="Directory for optimizer run artifacts",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Create a durable skill optimization run directory."""
        roots = resolve_skill_roots(path)
        manifests = scan_skill_roots(roots)
        match = next((m for m in manifests if m.name == skill_name), None)
        if match is None:
            console.print(f"[red]Skill '{skill_name}' not found.[/red]")
            raise typer.Exit(1)

        plan = build_skill_optimization_plan(
            match,
            skill_root=match.path.parent,
            objective=objective,
            evidence_paths=evidence or [],
        )
        resolved_run_dir = run_dir or default_optimizer_run_dir(match.name)
        state = initialize_skill_optimizer_run(
            manifest=match,
            plan=plan,
            run_dir=resolved_run_dir,
        )
        payload = {
            "run": summarize_optimizer_run_state(state),
            "run_state": state,
            "plan": plan,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        artifacts = state["artifacts"]
        console.print(
            Panel(
                f"{match.name}\n"
                f"run_id={state['run_id']}\n"
                f"state={artifacts['state_path']}\n"
                f"baseline={artifacts['baseline_skill']}",
                title="Skill Optimization Run Started",
            )
        )
        if plan["warnings"]:
            console.print("[yellow]Warnings:[/yellow]")
            for warning in plan["warnings"]:
                console.print(f"  - {warning}")

    @skills_app.command("optimize-status")
    def skills_optimize_status(
        run_state: Path = typer.Argument(
            ...,
            help="Optimizer run directory or run.json file",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Show durable skill optimization run status."""
        try:
            from brain.skills.optimizer_run import load_optimizer_run_state

            state = load_optimizer_run_state(run_state)
        except Exception as exc:
            console.print(f"[red]Could not load optimizer run state:[/red] {exc}")
            raise typer.Exit(1) from exc

        payload = summarize_optimizer_run_state(state)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        counters = payload["counters"]
        best = payload["best"] or {}
        console.print(
            Panel(
                f"{payload['skill']['name']}\n"
                f"run_id={payload['run_id']}\n"
                f"gates={counters['gates']} accepted={counters['accepted']} "
                f"rejected={counters['rejected']}\n"
                f"proposals={payload['proposal_count']} candidates={payload['candidate_count']}\n"
                f"best={best.get('source')} score={best.get('score')}",
                title="Skill Optimization Status",
            )
        )

    @skills_app.command("propose-edits")
    def skills_propose_edits(
        skill_name: str = typer.Argument(..., help="Name of the skill to improve"),
        evidence: list[Path] = typer.Option(
            ...,
            "--evidence",
            help="Scored rollout, replay, or benchmark evidence file (repeatable)",
        ),
        path: Optional[list[Path]] = typer.Option(
            None,
            "--path",
            help="Skill root directory (repeatable)",
        ),
        edit_budget: int = typer.Option(
            4,
            "--edit-budget",
            min=1,
            help="Maximum number of ranked evidence patterns to include",
        ),
        failure_threshold: float = typer.Option(
            0.8,
            "--failure-threshold",
            min=0.0,
            max=1.0,
            help="Normalized score below this is treated as failure evidence",
        ),
        success_threshold: float = typer.Option(
            0.95,
            "--success-threshold",
            min=0.0,
            max=1.0,
            help="Normalized score at or above this is treated as success evidence",
        ),
        output: Optional[Path] = typer.Option(
            None,
            "--output",
            help="Optional JSON or YAML edit proposal file to write",
        ),
        run_state: Optional[Path] = typer.Option(
            None,
            "--run-state",
            help="Update an optimizer run directory or run.json file with this proposal",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Propose bounded SkillOpt-style edits from scored evidence."""
        roots = resolve_skill_roots(path)
        manifests = scan_skill_roots(roots)
        match = next((m for m in manifests if m.name == skill_name), None)
        if match is None:
            console.print(f"[red]Skill '{skill_name}' not found.[/red]")
            raise typer.Exit(1)

        try:
            records = load_skill_evidence(evidence)
            skill_text = (match.path / "SKILL.md").read_text(encoding="utf-8")
        except Exception as exc:
            console.print(f"[red]Could not load evidence:[/red] {exc}")
            raise typer.Exit(1) from exc

        proposal = build_skill_edit_proposal(
            match,
            skill_text=skill_text,
            evidence=records,
            edit_budget=edit_budget,
            failure_threshold=failure_threshold,
            success_threshold=success_threshold,
        )
        written_output = output
        if written_output is None and run_state is not None:
            written_output = next_optimizer_proposal_path(run_state)
        if written_output is not None:
            _write_payload(proposal, written_output)

        run_summary = None
        run_state_written = None
        if run_state is not None:
            updated_state = record_edit_proposal_in_optimizer_run_file(
                run_state,
                proposal=proposal,
                proposal_path=str(written_output.expanduser().resolve())
                if written_output is not None
                else None,
            )
            run_state_written = str(resolve_optimizer_state_path(run_state))
            run_summary = summarize_optimizer_run_state(updated_state)

        payload = {
            "proposal": proposal,
            "output": str(written_output.expanduser().resolve()) if written_output else None,
            "run_state_written": run_state_written,
            "run": run_summary,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        summary = proposal["evidence_summary"]
        console.print(
            Panel(
                f"{match.name}\n"
                f"records={summary['total_records']} failures={summary['failure_records']} "
                f"successes={summary['success_records']}\n"
                f"edits={len(proposal['patch']['edits'])}",
                title="Skill Edit Proposal",
            )
        )
        if written_output is not None:
            console.print(f"[green]Wrote edit proposal:[/green] {written_output}")
        if run_state_written:
            console.print(f"[green]Updated optimizer run:[/green] {run_state_written}")
        if proposal["warnings"]:
            console.print("[yellow]Warnings:[/yellow]")
            for warning in proposal["warnings"]:
                console.print(f"  - {warning}")

    @skills_app.command("build-candidate")
    def skills_build_candidate(
        skill_name: str = typer.Argument(..., help="Name of the skill to materialize"),
        edits: Path = typer.Option(
            ...,
            "--edits",
            help="JSON or YAML SkillOpt-style edit proposal",
        ),
        path: Optional[list[Path]] = typer.Option(
            None,
            "--path",
            help="Skill root directory (repeatable)",
        ),
        run_state: Optional[Path] = typer.Option(
            None,
            "--run-state",
            help="Update an optimizer run directory or run.json file with this candidate",
        ),
        candidate_output: Optional[Path] = typer.Option(
            None,
            "--candidate-output",
            help="Candidate SKILL.md path to write. Defaults to run candidates directory.",
        ),
        apply_report_output: Optional[Path] = typer.Option(
            None,
            "--apply-report-output",
            help="Optional JSON apply report path. Defaults next to the candidate.",
        ),
        edit_budget: Optional[int] = typer.Option(
            None,
            "--edit-budget",
            min=1,
            help="Maximum number of edits to apply",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Materialize a candidate SKILL.md from a bounded edit proposal."""
        roots = resolve_skill_roots(path)
        manifests = scan_skill_roots(roots)
        match = next((m for m in manifests if m.name == skill_name), None)
        if match is None:
            console.print(f"[red]Skill '{skill_name}' not found.[/red]")
            raise typer.Exit(1)
        if candidate_output is None and run_state is None:
            console.print("[red]Provide --run-state or --candidate-output for the candidate.[/red]")
            raise typer.Exit(1)

        skill_md = match.path / "SKILL.md"
        try:
            current = skill_md.read_text(encoding="utf-8")
            edit_items = load_skill_edits(edits.read_text(encoding="utf-8"))
        except Exception as exc:
            console.print(f"[red]Could not load edits:[/red] {exc}")
            raise typer.Exit(1) from exc

        result = apply_skill_edits(current, edit_items, edit_budget=edit_budget)
        validation = _validate_candidate_skill(match.path, result.content)
        if validation["errors"]:
            payload = {
                **result.to_dict(include_content=False),
                "skill": {
                    "name": match.name,
                    "path": str(match.path),
                    "skill_md": str(skill_md),
                },
                "candidate_written": None,
                "apply_report_written": None,
                "run_state_written": None,
                "run": None,
                "validation": validation,
            }
            if json_out:
                typer.echo(json.dumps(payload, indent=2))
            else:
                console.print("[red]Candidate validation failed; no candidate was written.[/red]")
                for error in validation["errors"]:
                    console.print(f"  {error}")
            raise typer.Exit(1)

        candidate_path = candidate_output or next_optimizer_candidate_path(run_state)  # type: ignore[arg-type]
        candidate_path = candidate_path.expanduser().resolve()
        candidate_path.parent.mkdir(parents=True, exist_ok=True)
        candidate_path.write_text(result.content, encoding="utf-8")
        candidate_hash = hashlib.sha256(result.content.encode("utf-8")).hexdigest()[:16]

        report_payload = {
            **result.to_dict(include_content=False),
            "skill": {
                "name": match.name,
                "path": str(match.path),
                "skill_md": str(skill_md),
            },
            "candidate": {
                "path": str(candidate_path),
                "content_hash": candidate_hash,
            },
            "source_proposal_path": str(edits.expanduser().resolve()),
            "validation": validation,
        }
        if apply_report_output is None:
            apply_report_output = candidate_path.with_suffix(".apply-report.json")
        _write_payload(report_payload, apply_report_output)

        run_summary = None
        run_state_written = None
        if run_state is not None:
            updated_state = record_candidate_in_optimizer_run_file(
                run_state,
                candidate={
                    "path": str(candidate_path),
                    "content_hash": candidate_hash,
                    "source_proposal_path": str(edits.expanduser().resolve()),
                    "apply_report_path": str(apply_report_output.expanduser().resolve()),
                    "applied_count": result.applied_count,
                    "skipped_count": result.skipped_count,
                    "changed": result.changed,
                    "validation": validation,
                },
            )
            run_state_written = str(resolve_optimizer_state_path(run_state))
            run_summary = summarize_optimizer_run_state(updated_state)

        payload = {
            **result.to_dict(include_content=False),
            "skill": {
                "name": match.name,
                "path": str(match.path),
                "skill_md": str(skill_md),
            },
            "candidate_written": str(candidate_path),
            "candidate": {
                "path": str(candidate_path),
                "content_hash": candidate_hash,
            },
            "source_proposal_path": str(edits.expanduser().resolve()),
            "apply_report_written": str(apply_report_output.expanduser().resolve()),
            "run_state_written": run_state_written,
            "run": run_summary,
            "validation": validation,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        console.print(
            Panel(
                f"{match.name}\n"
                f"applied={result.applied_count} skipped={result.skipped_count}\n"
                f"candidate={candidate_path}",
                title="Skill Candidate Built",
            )
        )
        console.print(f"[green]Wrote apply report:[/green] {apply_report_output}")
        if run_state_written:
            console.print(f"[green]Updated optimizer run:[/green] {run_state_written}")

    @skills_app.command("apply-edits")
    def skills_apply_edits(
        skill_name: str = typer.Argument(..., help="Name of the skill to patch"),
        edits: Path = typer.Option(
            ...,
            "--edits",
            help="JSON or YAML file containing SkillOpt-style edits",
        ),
        path: Optional[list[Path]] = typer.Option(
            None,
            "--path",
            help="Skill root directory (repeatable)",
        ),
        edit_budget: Optional[int] = typer.Option(
            None,
            "--edit-budget",
            min=1,
            help="Maximum number of edits to apply",
        ),
        candidate_output: Optional[Path] = typer.Option(
            None,
            "--candidate-output",
            help="Write candidate SKILL.md content to this file",
        ),
        write: bool = typer.Option(
            False,
            "--write/--dry-run",
            help="Write the candidate back to SKILL.md. Defaults to dry-run.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Apply bounded SkillOpt-style edits to a skill."""
        roots = resolve_skill_roots(path)
        manifests = scan_skill_roots(roots)
        match = next((m for m in manifests if m.name == skill_name), None)
        if match is None:
            console.print(f"[red]Skill '{skill_name}' not found.[/red]")
            raise typer.Exit(1)

        skill_md = match.path / "SKILL.md"
        try:
            current = skill_md.read_text(encoding="utf-8")
            edit_items = load_skill_edits(edits.read_text(encoding="utf-8"))
        except Exception as exc:
            console.print(f"[red]Could not load edits:[/red] {exc}")
            raise typer.Exit(1) from exc

        result = apply_skill_edits(current, edit_items, edit_budget=edit_budget)
        validation = _validate_candidate_skill(match.path, result.content)
        written = False
        if candidate_output is not None:
            candidate_output = candidate_output.expanduser().resolve()
            candidate_output.parent.mkdir(parents=True, exist_ok=True)
            candidate_output.write_text(result.content, encoding="utf-8")
        if write:
            if validation["errors"]:
                console.print("[red]Candidate validation failed; SKILL.md was not written.[/red]")
                for error in validation["errors"]:
                    console.print(f"  {error}")
                raise typer.Exit(1)
            skill_md.write_text(result.content, encoding="utf-8")
            written = result.changed

        payload = {
            **result.to_dict(include_content=False),
            "skill": {
                "name": match.name,
                "path": str(match.path),
                "skill_md": str(skill_md),
            },
            "dry_run": not write,
            "written": written,
            "candidate_output": str(candidate_output) if candidate_output else None,
            "validation": validation,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        status = "written" if written else "dry-run" if not write else "unchanged"
        console.print(
            Panel(
                f"{match.name}\n"
                f"applied={result.applied_count} skipped={result.skipped_count}\n"
                f"validation_errors={len(validation['errors'])}",
                title=f"Skill Edits {status}",
            )
        )
        report_table = Table(title="Edit Apply Report")
        report_table.add_column("#", style="dim")
        report_table.add_column("Op", style="cyan")
        report_table.add_column("Status", style="green")
        report_table.add_column("Reason", style="white")
        for report in result.reports:
            report_table.add_row(
                str(report.index),
                report.op,
                report.status,
                report.reason,
            )
        console.print(report_table)
        if validation["warnings"]:
            console.print("[yellow]Validation warnings:[/yellow]")
            for warning in validation["warnings"]:
                console.print(f"  - {warning}")

    @skills_app.command("gate-candidate")
    def skills_gate_candidate(
        skill_name: str = typer.Argument(..., help="Name of the skill being optimized"),
        baseline_score: float = typer.Option(
            ...,
            "--baseline-score",
            help="Held-out selection score for the current baseline skill",
        ),
        candidate_score: float = typer.Option(
            ...,
            "--candidate-score",
            help="Held-out selection score for the candidate skill",
        ),
        path: Optional[list[Path]] = typer.Option(
            None,
            "--path",
            help="Skill root directory (repeatable)",
        ),
        candidate: Optional[Path] = typer.Option(
            None,
            "--candidate",
            help="Optional candidate SKILL.md path for provenance",
        ),
        edit_report: Optional[Path] = typer.Option(
            None,
            "--edit-report",
            help="Optional apply-edits report to attach to rejection buffer",
        ),
        rejected_buffer: Optional[Path] = typer.Option(
            None,
            "--rejected-buffer",
            help="Write rejected-edit buffer entry here when the gate rejects",
        ),
        antahkarana_db: Optional[Path] = typer.Option(
            None,
            "--antahkarana-db",
            help="Record the gate outcome into an Antahkarana SQLite database",
        ),
        run_state: Optional[Path] = typer.Option(
            None,
            "--run-state",
            help="Update an optimizer run directory or run.json file with this gate",
        ),
        output: Optional[Path] = typer.Option(
            None,
            "--output",
            help="Optional JSON or YAML gate result file to write",
        ),
        min_delta: float = typer.Option(
            0.0,
            "--min-delta",
            min=0.0,
            help="Minimum positive improvement required above baseline",
        ),
        fail_on_reject: bool = typer.Option(
            False,
            "--fail-on-reject/--no-fail-on-reject",
            help="Exit non-zero when the candidate is rejected",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Gate a candidate skill by strict held-out score improvement."""
        roots = resolve_skill_roots(path)
        manifests = scan_skill_roots(roots)
        match = next((m for m in manifests if m.name == skill_name), None)
        if match is None:
            console.print(f"[red]Skill '{skill_name}' not found.[/red]")
            raise typer.Exit(1)

        try:
            gate = evaluate_selection_gate(
                baseline_score=baseline_score,
                candidate_score=candidate_score,
                min_delta=min_delta,
            )
        except ValueError as exc:
            console.print(f"[red]Invalid gate score:[/red] {exc}")
            raise typer.Exit(1) from exc

        candidate_payload = _candidate_provenance(candidate)
        skill_payload = {
            "name": match.name,
            "path": str(match.path),
            "content_hash": match.content_hash,
        }
        edit_report_payload = _load_optional_payload(edit_report)
        payload = {
            "skill": skill_payload,
            "candidate": candidate_payload,
            "gate": gate.to_dict(),
            "accepted": gate.accepted,
            "rejected_buffer_written": None,
            "antahkarana": None,
            "run_state_written": None,
            "run": None,
        }
        if rejected_buffer is not None and not gate.accepted:
            entry = build_rejected_edit_buffer_entry(
                skill=skill_payload,
                candidate=candidate_payload,
                gate=gate,
                edit_report=edit_report_payload,
            )
            _write_payload(entry, rejected_buffer)
            payload["rejected_buffer_written"] = str(rejected_buffer.expanduser().resolve())
        if antahkarana_db is not None:
            antahkarana_db = antahkarana_db.expanduser().resolve()
            antahkarana_db.parent.mkdir(parents=True, exist_ok=True)
            payload["antahkarana"] = record_skill_gate_to_antahkarana_db(
                antahkarana_db,
                skill=skill_payload,
                candidate=candidate_payload,
                gate=gate,
                rejected_buffer_path=payload["rejected_buffer_written"],
                edit_report=edit_report_payload,
            )
        if run_state is not None:
            updated_state = record_gate_in_optimizer_run_file(
                run_state,
                gate=gate,
                candidate=candidate_payload,
                rejected_buffer_path=payload["rejected_buffer_written"],
                antahkarana=payload["antahkarana"],
            )
            payload["run_state_written"] = str(resolve_optimizer_state_path(run_state))
            payload["run"] = summarize_optimizer_run_state(updated_state)
        if output is not None:
            _write_payload(payload, output)

        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if fail_on_reject and not gate.accepted:
                raise typer.Exit(1)
            return

        status = "ACCEPT" if gate.accepted else "REJECT"
        console.print(
            Panel(
                f"{match.name}\n"
                f"baseline={gate.baseline_score:.6g} candidate={gate.candidate_score:.6g}\n"
                f"delta={gate.delta:.6g} reason={gate.reason}",
                title=f"Selection Gate {status}",
            )
        )
        if payload["rejected_buffer_written"]:
            console.print(
                f"[yellow]Wrote rejected-edit buffer:[/yellow] {payload['rejected_buffer_written']}"
            )
        if payload["antahkarana"]:
            console.print(
                f"[green]Recorded Antahkarana trace:[/green] {payload['antahkarana']['trace_id']}"
            )
        if payload["run_state_written"]:
            console.print(f"[green]Updated optimizer run:[/green] {payload['run_state_written']}")
        if fail_on_reject and not gate.accepted:
            raise typer.Exit(1)

    @skills_app.command("add")
    def skills_add(
        source: Path = typer.Argument(..., help="Path to skill folder or .zip archive"),
        path: Optional[Path] = typer.Option(
            None,
            "--path",
            help="Target skill root directory (default: ./skills)",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Import a skill folder or zip archive into the skill root."""
        target_root = (path or Path.cwd() / "skills").expanduser().resolve()
        target_root.mkdir(parents=True, exist_ok=True)

        if source.suffix == ".zip" and source.is_file():
            import tempfile

            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                with zipfile.ZipFile(source, "r") as zf:
                    zf.extractall(tmp_path)
                extracted = [d for d in tmp_path.iterdir() if d.is_dir()]
                if len(extracted) != 1:
                    console.print("[red]Zip must contain exactly one skill folder.[/red]")
                    raise typer.Exit(1)
                skill_dir = extracted[0]
                errors = validate_skill_folder(skill_dir)
                err_list = [e for e in errors if e.severity == SkillValidationSeverity.ERROR]
                if err_list:
                    console.print("[red]Validation failed:[/red]")
                    for e in err_list:
                        console.print(f"  {e}")
                    raise typer.Exit(1)
                dest = target_root / skill_dir.name
                if dest.exists():
                    console.print(f"[red]Skill folder already exists: {dest}[/red]")
                    raise typer.Exit(1)
                shutil.copytree(skill_dir, dest)
        elif source.is_dir():
            errors = validate_skill_folder(source)
            err_list = [e for e in errors if e.severity == SkillValidationSeverity.ERROR]
            if err_list:
                console.print("[red]Validation failed:[/red]")
                for e in err_list:
                    console.print(f"  {e}")
                raise typer.Exit(1)
            dest = target_root / source.name
            if dest.exists():
                console.print(f"[red]Skill folder already exists: {dest}[/red]")
                raise typer.Exit(1)
            shutil.copytree(source, dest)
        else:
            console.print("[red]Source must be a directory or .zip file.[/red]")
            raise typer.Exit(1)

        result = {"added": str(dest), "name": dest.name}
        if json_out:
            typer.echo(json.dumps(result, indent=2))
        else:
            console.print(f"[green]Added skill '{dest.name}' to {target_root}[/green]")

    @skills_app.command("create")
    def skills_create(
        name: str = typer.Argument(..., help="Skill name (kebab-case)"),
        path: Optional[Path] = typer.Option(
            None,
            "--path",
            help="Target skill root directory (default: ./skills)",
        ),
        description: Optional[str] = typer.Option(
            None,
            "--description",
            "-d",
            help="Skill description",
        ),
        trigger: Optional[list[str]] = typer.Option(
            None,
            "--trigger",
            help="Concrete activation phrase (repeatable)",
        ),
        negative_trigger: Optional[list[str]] = typer.Option(
            None,
            "--negative-trigger",
            help="Phrase that should not activate this skill (repeatable)",
        ),
        instruction: Optional[list[str]] = typer.Option(
            None,
            "--instruction",
            help="Workflow instruction to include in SKILL.md (repeatable)",
        ),
        example: Optional[list[str]] = typer.Option(
            None,
            "--example",
            help="Example request or behavior to include in SKILL.md (repeatable)",
        ),
        success_criterion: Optional[list[str]] = typer.Option(
            None,
            "--success-criterion",
            help="Observable success criterion for this skill (repeatable)",
        ),
        failure_mode: Optional[list[str]] = typer.Option(
            None,
            "--failure-mode",
            help="Known failure mode or boundary condition (repeatable)",
        ),
        validation_command: Optional[list[str]] = typer.Option(
            None,
            "--validation-command",
            help="Validation command for this skill (repeatable)",
        ),
        allowed_tool: Optional[list[str]] = typer.Option(
            None,
            "--allowed-tool",
            help="Tool or tool namespace this skill may use (repeatable)",
        ),
        required_tool: Optional[list[str]] = typer.Option(
            None,
            "--required-tool",
            help="Tool or tool namespace required for this skill (repeatable)",
        ),
        trust_level: str = typer.Option(
            "local",
            "--trust-level",
            help="Skill trust level: local, reviewed, trusted, experimental, or deprecated",
        ),
        safety_class: str = typer.Option(
            "standard",
            "--safety-class",
            help="Skill safety class: read_only, standard, write, network, privileged, or destructive",
        ),
        eval_cases: bool = typer.Option(
            True,
            "--eval-cases/--no-eval-cases",
            help="Create references/eval_cases.yaml with train/selection/test cases",
        ),
        slow_update: bool = typer.Option(
            True,
            "--slow-update/--no-slow-update",
            help="Include optimizer protected slow-update guidance markers",
        ),
        creation_brief: bool = typer.Option(
            True,
            "--creation-brief/--no-creation-brief",
            help="Create references/creation_brief.yaml with builder intent and capability contract",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Scaffold a new optimizer-ready skill folder."""
        if not re.match(r"^[a-z0-9]+(-[a-z0-9]+)*$", name):
            console.print("[red]Skill name must be kebab-case (e.g. my-skill).[/red]")
            raise typer.Exit(1)
        valid_trust_levels = {"local", "reviewed", "trusted", "experimental", "deprecated"}
        if trust_level not in valid_trust_levels:
            console.print(
                "[red]trust_level must be one of: "
                + ", ".join(sorted(valid_trust_levels))
                + "[/red]"
            )
            raise typer.Exit(1)
        valid_safety_classes = {
            "read_only",
            "standard",
            "write",
            "network",
            "privileged",
            "destructive",
        }
        if safety_class not in valid_safety_classes:
            console.print(
                "[red]safety_class must be one of: "
                + ", ".join(sorted(valid_safety_classes))
                + "[/red]"
            )
            raise typer.Exit(1)

        target_root = (path or Path.cwd() / "skills").expanduser().resolve()
        skill_dir = target_root / name
        if skill_dir.exists():
            console.print(f"[red]Skill folder already exists: {skill_dir}[/red]")
            raise typer.Exit(1)

        desc = description or f"Describe what {name} does and when to use it."
        spec = SkillScaffoldSpec(
            name=name,
            description=desc,
            triggers=trigger or [],
            negative_triggers=negative_trigger or [],
            instructions=instruction or [],
            examples=example or [],
            success_criteria=success_criterion or [],
            failure_modes=failure_mode or [],
            validation_commands=validation_command or [],
            allowed_tools=allowed_tool or [],
            required_tools=required_tool or [],
            trust_level=trust_level,
            safety_class=safety_class,
            include_eval_cases=eval_cases,
            include_slow_update=slow_update,
            include_creation_brief=creation_brief,
        )
        files = build_skill_scaffold(spec)
        skill_dir.mkdir(parents=True, exist_ok=True)
        for relative_path, content in files.items():
            output_path = skill_dir / relative_path
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(content, encoding="utf-8")
        directories = ["scripts", "references", "rules", "assets"]
        for dirname in directories:
            (skill_dir / dirname).mkdir(exist_ok=True)

        validation = f"sb skills validate --path {target_root} --strict"
        payload = {
            "created": str(skill_dir),
            "name": name,
            "files": sorted(files),
            "directories": directories,
            "validation_command": validation,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        console.print(f"[green]Created skill scaffold at {skill_dir}[/green]")
        console.print("Next steps:")
        console.print("  1. Edit SKILL.md with your instructions")
        console.print("  2. Review references/creation_brief.yaml and score eval cases")
        console.print("  3. Run: " + validation)

    @skills_app.command("install")
    def skills_install(
        package: str = typer.Argument(
            ..., help="PyPI package name to install (e.g. secondbrain-skill-travel)"
        ),
        upgrade: bool = typer.Option(False, "--upgrade", "-U", help="Pass --upgrade to pip"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Install a skill pack from PyPI and discover its registered skills."""
        import subprocess
        import sys

        pip_cmd = [sys.executable, "-m", "pip", "install", package]
        if upgrade:
            pip_cmd.append("--upgrade")

        console.print(f"[dim]Installing {package}...[/dim]")
        result = subprocess.run(pip_cmd, capture_output=True, text=True)  # noqa: S603
        if result.returncode != 0:
            console.print(f"[red]pip install failed:[/red]\n{result.stderr.strip()}")
            raise typer.Exit(1)

        console.print(f"[green]Installed {package}[/green]")

        # Discover newly registered skills
        from brain.skills.entrypoints import list_installed_plugins

        plugins = list_installed_plugins()
        relevant = [p for p in plugins if package.lower() in (p.get("package") or "").lower()]

        if json_out:
            typer.echo(json.dumps({"package": package, "plugins": plugins}, indent=2))
            return

        if relevant:
            console.print("\n[bold]Registered skill(s):[/bold]")
            for p in relevant:
                status = "[green]ok[/green]" if p["ok"] else "[red]error[/red]"
                console.print(f"  {status}  {p['skill_name']}  [dim]{p.get('root', '')}[/dim]")
            console.print("\nRun [bold]sb skills list[/bold] to see all available skills.")
        else:
            console.print(
                f"[yellow]No brain.skills entry points found for '{package}'.[/yellow]\n"
                "The package may not declare entry points, or you may need to restart your shell."
            )

    @skills_app.command("installed")
    def skills_installed(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """List skill packs installed via PyPI entry points (brain.skills group)."""
        from brain.skills.entrypoints import list_installed_plugins

        plugins = list_installed_plugins()

        if json_out:
            typer.echo(json.dumps({"count": len(plugins), "plugins": plugins}, indent=2))
            return

        if not plugins:
            console.print("[dim]No installed skill plugins found.[/dim]")
            console.print("Install one with: [bold]sb skills install <package>[/bold]")
            return

        table = Table(title="Installed Skill Plugins (brain.skills entry points)")
        table.add_column("Skill Name", style="cyan")
        table.add_column("Package", style="magenta")
        table.add_column("Root", style="dim")
        table.add_column("Status", style="green")
        for p in plugins:
            status = "[green]ok[/green]" if p["ok"] else f"[red]{p.get('error', 'error')}[/red]"
            table.add_row(
                p["skill_name"],
                p.get("package") or "—",
                p.get("root") or "—",
                status,
            )
        console.print(table)

    @skills_app.command("pack")
    def skills_pack(
        skill_name: str = typer.Argument(..., help="Name of the skill to pack"),
        path: Optional[list[Path]] = typer.Option(
            None,
            "--path",
            help="Skill root directory (repeatable)",
        ),
        output: Optional[Path] = typer.Option(
            None,
            "-o",
            "--output",
            help="Output zip path (default: <name>.zip)",
        ),
    ):
        """Pack a skill folder into a zip archive for sharing."""
        roots = resolve_skill_roots(path)
        manifests = scan_skill_roots(roots)
        match = next((m for m in manifests if m.name == skill_name), None)
        if match is None:
            console.print(f"[red]Skill '{skill_name}' not found.[/red]")
            raise typer.Exit(1)

        errors = validate_skill_folder(match.path)
        err_list = [e for e in errors if e.severity == SkillValidationSeverity.ERROR]
        if err_list:
            console.print("[red]Validation failed -- fix errors before packing:[/red]")
            for e in err_list:
                console.print(f"  {e}")
            raise typer.Exit(1)

        out_path = output or Path(f"{skill_name}.zip")
        with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for file in sorted(match.path.rglob("*")):
                if file.is_file():
                    arcname = str(file.relative_to(match.path.parent))
                    zf.write(file, arcname)

        console.print(f"[green]Packed '{skill_name}' -> {out_path}[/green]")


def _write_optimization_plan(plan: dict, output: Path) -> None:
    _write_payload(plan, output)


def _validate_candidate_skill(skill_dir: Path, content: str) -> dict:
    import tempfile

    with tempfile.TemporaryDirectory(prefix="sb-skill-candidate-") as tmp:
        candidate_dir = Path(tmp) / skill_dir.name
        shutil.copytree(skill_dir, candidate_dir, symlinks=True)
        (candidate_dir / "SKILL.md").write_text(content, encoding="utf-8")
        results = validate_skill_folder(candidate_dir, strict=True)
    return {
        "valid": not any(item.severity == SkillValidationSeverity.ERROR for item in results),
        "errors": [str(item) for item in results if item.severity == SkillValidationSeverity.ERROR],
        "warnings": [
            str(item) for item in results if item.severity == SkillValidationSeverity.WARNING
        ],
    }


def _write_payload(payload: dict[str, Any], output: Path) -> None:
    output = output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.suffix.lower() == ".json":
        output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return
    output.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")


def _load_optional_payload(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(raw) if isinstance(raw, dict) else {}


def _candidate_provenance(candidate: Path | None) -> dict[str, Any]:
    if candidate is None:
        return {}
    resolved = candidate.expanduser().resolve()
    payload: dict[str, Any] = {"path": str(resolved)}
    if resolved.is_file():
        text = resolved.read_text(encoding="utf-8")
        payload["content_hash"] = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    else:
        payload["missing"] = True
    return payload
