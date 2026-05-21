"""Open-loops and decision extraction commands."""

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, Optional

import typer
from rich.table import Table

from brain.cli._factory import (
    console,
    get_artifact_store,
    get_decision_catalog,
    get_event_log,
)
from brain.config import get_settings
from brain.open_loops import _norm_key, resolve_open_loops, scan_open_loops

# Marker prefixes attached by the meeting extractor — repeated and nested
# variations of the same logical follow-up differ only by these. Strip them
# before keying so dedup actually collapses near-duplicates.
_PREFIX_STRIP_RE = re.compile(
    r"^\s*(?:[-*]\s*)?(?:\[(?:Follow-?up|Risk|TODO|OPENLOOP|Decision|Action)\]\s*[-:]?\s*)+",
    re.IGNORECASE,
)


def _loop_dedup_key(body: str) -> str:
    s = body
    # The meeting extractor produces variants like ``[Follow-up] - "[Follow-up] ...``
    # where quotes and marker prefixes alternate. Strip both in a loop until
    # the body stabilises so all variants collapse to the same key.
    for _ in range(8):
        new = s.strip().strip('"').strip("'").strip()
        new = _PREFIX_STRIP_RE.sub("", new)
        if new == s:
            break
        s = new
    return _norm_key(s)[:80]


@dataclass
class DecisionFinding:
    id: str
    severity: Literal["OPEN", "RESOLVED", "DEFERRED"]
    title: str
    area: str
    context: str
    next_action: str | None = None


@dataclass
class DecisionReport:
    source_file: str
    extracted_at: str  # ISO datetime
    findings: list[DecisionFinding]

    @property
    def open_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "OPEN")

    @property
    def recommendation(self) -> str:
        n = self.open_count
        return f"Review {n} open item{'s' if n != 1 else ''}" if n else "All items resolved"

    def to_dict(self) -> dict:
        import dataclasses

        return {
            "source_file": self.source_file,
            "extracted_at": self.extracted_at,
            "recommendation": self.recommendation,
            "open_count": self.open_count,
            "findings": [dataclasses.asdict(f) for f in self.findings],
        }


def _map_status(d: dict) -> Literal["OPEN", "RESOLVED", "DEFERRED"]:
    text = (d.get("text", "") + d.get("title", "")).lower()
    if any(w in text for w in ("resolved", "done", "closed", "completed")):
        return "RESOLVED"
    if any(w in text for w in ("deferred", "postponed", "later", "backlog")):
        return "DEFERRED"
    return "OPEN"


def _get_karma_pending_actions() -> list[dict]:
    """Fetch pending next-actions from the Karma ledger, if available."""
    try:
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.contracts import LayerID
        from brain.config import get_settings

        settings = get_settings()
        db_path = settings.paths.antahkarana_db_path
        if not Path(db_path).exists():
            return []
        stack = build_stack(db_path)
        handler = stack.get_handler(LayerID.KARMA)
        if handler is None:
            return []
        return [
            {
                "id": a.id,
                "karma_id": a.karma_id,
                "description": a.description,
                "source": a.source,
                "due_date": a.due_date,
                "goal_id": a.goal_id,
            }
            for a in handler.get_pending_actions(limit=30)
        ]
    except Exception:
        return []


def register(app: typer.Typer) -> None:
    @app.command("open-loops")
    def open_loops(
        vault_path: Optional[Path] = typer.Option(None, "--vault", "-v", help="Path to vault"),
    ):
        """Scan vault for TODO/OPENLOOP markers and output a prioritized list."""
        settings = get_settings()
        if vault_path is None:
            vault_path = settings.paths.vault
        event_log = get_event_log()
        vault_path = Path(vault_path)
        if not vault_path.exists():
            console.print(f"[red]Vault not found:[/red] {vault_path}")
            raise typer.Exit(1)

        artifact_store = get_artifact_store()
        structured_open_loops = artifact_store.list_open_loops(limit=500)
        items = scan_open_loops(vault_path=vault_path, limit=500)
        todos = [i for i in items if i["kind"] == "TODO"]
        openloops = [i for i in items if i["kind"] == "OPENLOOP"]

        # Display TODOs
        if todos:
            table = Table(title="TODOs", show_lines=True)
            table.add_column("File", style="cyan", max_width=30)
            table.add_column("Line", justify="right", style="dim")
            table.add_column("Task", style="white")

            for todo in todos:
                table.add_row(todo["path"], str(todo["line"]), todo["text"][:80])

            console.print(table)
        else:
            console.print("[dim]No TODOs found[/dim]")

        # Dedup the artifact-store rows: the store keeps near-duplicates of
        # the same logical loop (with/without ``[Follow-up]`` prefix, quoted
        # variants, list-bullet copies). Collapse them by normalized body.
        deduped_structured = []
        seen_bodies: set[str] = set()
        for loop in structured_open_loops:
            key = _loop_dedup_key(loop.body)
            if not key:
                continue
            if key in seen_bodies:
                continue
            seen_bodies.add(key)
            deduped_structured.append(loop)

        # Display Open Loops
        if deduped_structured or openloops:
            console.print()
            table = Table(title="Open Loops (Waiting/Blocked)", show_lines=True)
            table.add_column("File", style="cyan", max_width=30)
            table.add_column("Line", justify="right", style="dim")
            table.add_column("Waiting For", style="yellow")

            for loop in deduped_structured[:20]:
                evidence = ", ".join(loop.evidence_refs[:1]) or "artifact"
                table.add_row(evidence, "-", loop.body[:80])
            for loop in openloops:
                table.add_row(loop["path"], str(loop["line"]), loop["text"][:80])

            console.print(table)
        else:
            console.print("[dim]No open loops found[/dim]")

        # Display Karma Next-Actions
        karma_actions = _get_karma_pending_actions()
        if karma_actions:
            console.print()
            table = Table(title="Karma Next-Actions (from lessons & regrets)", show_lines=True)
            table.add_column("ID", style="cyan", max_width=10)
            table.add_column("Source", style="dim")
            table.add_column("Action", style="yellow")
            table.add_column("Due", style="red", max_width=12)

            for a in karma_actions:
                table.add_row(
                    a["id"][:8],
                    a["source"],
                    a["description"][:80],
                    a.get("due_date") or "",
                )
            console.print(table)

        # Summary
        karma_count = len(karma_actions)
        parts = [f"{len(todos)} TODOs", f"{len(openloops)} open loops"]
        if karma_count:
            parts.append(f"{karma_count} karma actions")
        console.print(f"\n[bold]Summary:[/bold] {', '.join(parts)}")

        # Log the action
        event_log.log_action(
            action_type="open-loops",
            description="Scanned vault for open loops",
            output_data={
                "todo_count": len(todos),
                "openloop_count": len(openloops),
                "karma_action_count": karma_count,
            },
        )

    @app.command("open-loops-fix")
    def open_loops_fix(
        vault_path: Optional[Path] = typer.Option(None, "--vault", "-v", help="Path to vault"),
        dry_run: bool = typer.Option(
            False, "--dry-run", "-n", help="Show what would be resolved without changing files"
        ),
        indices: Optional[str] = typer.Option(
            None, "--pick", "-p", help="Comma-separated 1-based indices to resolve (e.g. '1,3,5')"
        ),
        all_items: bool = typer.Option(
            False, "--all", "-a", help="Resolve all items without prompting"
        ),
    ):
        """Resolve TODO/OPENLOOP markers by replacing them with DONE."""
        settings = get_settings()
        if vault_path is None:
            vault_path = settings.paths.vault
        event_log = get_event_log()
        vault_path = Path(vault_path)
        if not vault_path.exists():
            console.print(f"[red]Vault not found:[/red] {vault_path}")
            raise typer.Exit(1)

        items = scan_open_loops(vault_path=vault_path, limit=500)
        if not items:
            console.print("[green]Nothing to fix — 0 TODOs, 0 open loops.[/green]")
            raise typer.Exit(0)

        # Show numbered list
        table = Table(title="Open Items", show_lines=True)
        table.add_column("#", justify="right", style="bold")
        table.add_column("Kind", style="magenta")
        table.add_column("File", style="cyan", max_width=30)
        table.add_column("Line", justify="right", style="dim")
        table.add_column("Text", style="white")
        for i, item in enumerate(items, 1):
            table.add_row(str(i), item["kind"], item["path"], str(item["line"]), item["text"][:80])
        console.print(table)

        # Determine which indices to resolve
        pick: list[int] | None = None
        if indices is not None:
            try:
                pick = [int(x.strip()) for x in indices.split(",") if x.strip()]
            except ValueError:
                console.print(
                    "[red]Invalid --pick value. Use comma-separated numbers (e.g. '1,3,5').[/red]"
                )
                raise typer.Exit(1)
            labels = ", ".join(f"#{i}" for i in pick)
            console.print(f"\n[bold]Selected:[/bold] {labels}")
        elif not all_items:
            # Interactive prompt
            console.print(f"\n[bold]{len(items)} item(s) found.[/bold]")
            answer = typer.prompt(
                "Resolve which? (all / comma-separated numbers / none)",
                default="all",
            )
            answer = answer.strip().lower()
            if answer in ("none", "n", ""):
                console.print("[dim]No changes made.[/dim]")
                raise typer.Exit(0)
            if answer not in ("all", "a"):
                try:
                    pick = [int(x.strip()) for x in answer.split(",") if x.strip()]
                except ValueError:
                    console.print(
                        "[red]Invalid input. Use 'all', 'none', or comma-separated numbers.[/red]"
                    )
                    raise typer.Exit(1)

        if dry_run:
            targets = (
                items if pick is None else [items[i - 1] for i in pick if 1 <= i <= len(items)]
            )
            console.print(f"\n[yellow]Dry run:[/yellow] would resolve {len(targets)} item(s):")
            for t in targets:
                console.print(f"  {t['path']}:{t['line']}  {t['kind']} → DONE: {t['text'][:60]}")
            raise typer.Exit(0)

        resolved = resolve_open_loops(vault_path, indices=pick)
        console.print(f"\n[green]Resolved {len(resolved)} item(s).[/green]")
        for r in resolved:
            console.print(f"  [dim]{r['path']}:{r['line']}[/dim]  {r['kind']} → DONE")

        event_log.log_action(
            action_type="open-loops-fix",
            description=f"Resolved {len(resolved)} TODO/OPENLOOP markers",
            output_data={
                "resolved_count": len(resolved),
                "items": [
                    {"path": r["path"], "line": r["line"], "kind": r["kind"]} for r in resolved
                ],
            },
        )

    @app.command("decision-extract")
    def decision_extract(
        md_file: Path = typer.Argument(..., help="Markdown file to extract decisions from"),
        vault_path: Optional[Path] = typer.Option(None, "--vault", "-v", help="Path to vault"),
        json_out: Optional[Path] = typer.Option(
            None, "--json-out", "-j", help="Write structured findings to this JSON file"
        ),
    ):
        """Extract decisions and action items from a markdown file."""
        settings = get_settings()
        if vault_path is None:
            vault_path = settings.paths.vault

        event_log = get_event_log()
        catalog = get_decision_catalog()

        md_file = Path(md_file)
        if not md_file.exists():
            console.print(f"[red]File not found:[/red] {md_file}")
            raise typer.Exit(1)

        if md_file.is_dir():
            console.print(
                f"[red]Error:[/red] {md_file} is a directory. Please specify a markdown file."
            )
            console.print("[dim]Tip: use `sb open-loops` to scan all files in the vault.[/dim]")
            raise typer.Exit(1)

        content = md_file.read_text(encoding="utf-8")

        # Extract decisions
        decisions = []
        decision_pattern = (
            r"\*\*DECISION\s*\[([^\]]+)\](?:\*\*)?:?\*?\*?\s*(.+?)(?=\n\n|\*\*DECISION|\Z)"
        )
        for match in re.finditer(decision_pattern, content, re.DOTALL):
            date = match.group(1)
            text = match.group(2).strip()
            decisions.append({"date": date, "text": text, "source": str(md_file)})

        # Extract action items (TODOs that aren't completed)
        actions = []
        for line in content.split("\n"):
            if "TODO:" in line.upper() and not line.strip().startswith("~~"):
                text = re.sub(r".*TODO:?\s*", "", line, flags=re.IGNORECASE).strip()
                actions.append({"text": text, "source": str(md_file)})

        # Create output files
        vault_path = Path(vault_path)
        decisions_dir = vault_path / "03_decisions"
        inbox_dir = vault_path / "00_inbox"
        decisions_dir.mkdir(parents=True, exist_ok=True)
        inbox_dir.mkdir(parents=True, exist_ok=True)

        # Write decisions to decisions folder
        if decisions:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            decision_file = decisions_dir / f"extracted_{timestamp}.md"

            lines = [
                "---",
                f"title: Extracted Decisions from {md_file.name}",
                f"extracted_from: {md_file}",
                f"extracted_at: {datetime.now().isoformat()}",
                "---",
                "",
                "# Extracted Decisions",
                "",
            ]

            for d in decisions:
                lines.append(f"## Decision [{d['date']}]")
                lines.append("")
                lines.append(d["text"])
                lines.append("")
                lines.append(f"*Source: {d['source']}*")
                lines.append("")

            decision_file.write_text("\n".join(lines))
            console.print(f"[green]Decisions written to:[/green] {decision_file}")

        # Write action items to inbox
        if actions:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            action_file = inbox_dir / f"actions_{timestamp}.md"

            lines = [
                "---",
                f"title: Action Items from {md_file.name}",
                f"extracted_from: {md_file}",
                f"extracted_at: {datetime.now().isoformat()}",
                "---",
                "",
                "# Action Items",
                "",
            ]

            for a in actions:
                lines.append(f"- [ ] {a['text']}")

            lines.append("")
            lines.append(f"*Extracted from: {md_file}*")

            action_file.write_text("\n".join(lines))
            console.print(f"[green]Actions written to:[/green] {action_file}")

        # Write JSON report if requested
        if json_out:
            import json
            from datetime import timezone

            report = DecisionReport(
                source_file=str(md_file),
                extracted_at=datetime.now(timezone.utc).isoformat(),
                findings=[
                    DecisionFinding(
                        id=f"D{i + 1}",
                        severity=_map_status(d),
                        title=(d.get("text", "") or "")[:80],
                        area=str(md_file.stem),
                        context=d.get("text", ""),
                        next_action=d.get("action"),
                    )
                    for i, d in enumerate(decisions)
                ],
            )
            json_out = Path(json_out)
            json_out.parent.mkdir(parents=True, exist_ok=True)
            json_out.write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")
            console.print(f"[dim]JSON written → {json_out}[/dim]")

        # Summary
        console.print(
            f"\n[bold]Extracted:[/bold] {len(decisions)} decisions, {len(actions)} action items"
        )

        # Persist catalog records as first-class decisions.
        catalog_rows = catalog.extract_from_markdown(md_file)
        if catalog_rows:
            console.print(f"[dim]Catalog updated with {len(catalog_rows)} decision records.[/dim]")

        # Log the action
        event_log.log_action(
            action_type="decision-extract",
            description=f"Extracted decisions from {md_file}",
            input_data={"file": str(md_file)},
            output_data={
                "decision_count": len(decisions),
                "action_count": len(actions),
                "catalog_count": len(catalog_rows),
            },
        )
