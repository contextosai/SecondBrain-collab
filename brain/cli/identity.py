"""Semantic identity, lineage, and people graph commands."""

import json
from datetime import UTC, datetime, timedelta

import typer
from rich.json import JSON
from rich.table import Table

from brain.apple.index_store import AppleMailIndexStore
from brain.cli._factory import (
    console,
    get_apple_service,
    get_entity_registry,
    get_lineage_store,
    get_people_graph_service,
)
from brain.config import get_settings
from brain.db.topology import StateDatabase, resolve_db_path
from brain.identity import (
    RegistryRecord,
    generate_semantic_id,
    is_valid_semantic_id,
    parse_semantic_id,
)
from brain.projects.models import ScheduledTask
from brain.projects.store import ProjectStore
from brain.tasks import AgentTaskStore


def register(identity_app: typer.Typer) -> None:
    @identity_app.command("mint")
    def identity_mint(
        namespace: str = typer.Argument(..., help="Namespace, e.g. contextos"),
        entity_type: str = typer.Argument(..., help="Entity type, e.g. decision"),
        label: str = typer.Argument(..., help="Human label"),
        internal_type: str = typer.Option("generic", "--internal-type"),
        internal_id: str = typer.Option("", "--internal-id"),
        version: int = typer.Option(1, "--version"),
    ):
        sid = generate_semantic_id(namespace, entity_type, label, version=version)
        if internal_id:
            get_entity_registry().upsert(
                RegistryRecord(
                    semantic_id=sid,
                    internal_type=internal_type,
                    internal_id=internal_id,
                    version=version,
                    metadata={"label": label},
                )
            )
        console.print(f"[green]{sid}[/green]")

    @identity_app.command("parse")
    def identity_parse(value: str = typer.Argument(..., help="Semantic ID to parse")):
        parsed = parse_semantic_id(value)
        console.print(
            JSON(
                json.dumps(
                    {
                        "namespace": parsed.namespace,
                        "entity_type": parsed.entity_type,
                        "version": parsed.version,
                        "slug": parsed.slug,
                        "suffix": parsed.suffix,
                        "valid": is_valid_semantic_id(value),
                    },
                    indent=2,
                )
            )
        )

    @identity_app.command("link")
    def identity_link(
        from_semantic_id: str = typer.Argument(...),
        to_semantic_id: str = typer.Argument(...),
        relation: str = typer.Option("derived_from", "--relation"),
    ):
        link_id = get_lineage_store().link(from_semantic_id, to_semantic_id, relation)
        console.print(f"[green]Created lineage link:[/green] {link_id}")

    @identity_app.command("neighbors")
    def identity_neighbors(
        semantic_id: str = typer.Argument(...), limit: int = typer.Option(25, "--limit")
    ):
        rows = get_lineage_store().neighbors(semantic_id, limit=limit)
        console.print(JSON(json.dumps(rows, indent=2)))

    @identity_app.command("people-search")
    def people_search_cmd(
        query: str = typer.Argument("", help="Name, email, alias, or linked artifact text"),
        limit: int = typer.Option(10, "--limit", min=1, max=100),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        results = get_people_graph_service().people_search(query, limit=limit)
        if json_out:
            console.print(JSON.from_data({"results": results}))
            return
        table = Table(title="People")
        table.add_column("Person ID", style="cyan")
        table.add_column("Name", style="green")
        table.add_column("Emails")
        table.add_column("Team")
        table.add_column("Timezone")
        table.add_column("Accounts")
        table.add_column("Tasks", justify="right")
        table.add_column("Meetings", justify="right")
        for row in results:
            accounts = row.get("accounts") or {}
            rendered_accounts = ", ".join(
                f"{service}:{value}" for service, value in sorted(accounts.items())
            )
            table.add_row(
                row["person_id"],
                row["display_name"],
                ", ".join(row.get("emails") or []),
                str(row.get("team") or ""),
                str(row.get("timezone") or ""),
                rendered_accounts,
                str(row.get("task_count") or 0),
                str(row.get("meeting_count") or 0),
            )
        console.print(table)

    @identity_app.command("person-show")
    def person_show_cmd(
        person_id: str = typer.Argument(..., help="Canonical person_id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        payload = get_people_graph_service().people_get(person_id)
        if payload is None:
            console.print(f"[red]Unknown person_id:[/red] {person_id}")
            raise typer.Exit(1)
        if json_out:
            console.print(JSON.from_data(payload))
            return
        console.print(JSON(json.dumps(payload, indent=2)))

    @identity_app.command("person-relationships")
    def person_relationships_cmd(
        person_id: str = typer.Argument(..., help="Canonical person_id"),
        relationship_type: str = typer.Option(
            "", "--type", help="Optional relationship type filter"
        ),
        to_entity_type: str = typer.Option(
            "", "--target-type", help="Optional target entity type filter"
        ),
        source_kind: str = typer.Option("", "--source-kind", help="Optional source kind filter"),
        limit: int = typer.Option(25, "--limit", min=1, max=200),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        payload = get_people_graph_service().people_relationships(
            person_id,
            relationship_type=relationship_type.strip() or None,
            to_entity_type=to_entity_type.strip() or None,
            source_kind=source_kind.strip() or None,
            limit=limit,
        )
        if payload.get("error"):
            console.print(f"[red]{payload['error']}[/red]")
            raise typer.Exit(1)
        if json_out:
            console.print(JSON.from_data(payload))
            return
        rows = payload.get("relationships") or []
        table = Table(title=f"Relationships: {payload['display_name']}")
        table.add_column("Type", style="magenta")
        table.add_column("Target Type", style="cyan")
        table.add_column("Target ID")
        table.add_column("Confidence", justify="right")
        for row in rows:
            table.add_row(
                str(row.get("relationship_type") or ""),
                str(row.get("to_entity_type") or ""),
                str(row.get("to_entity_id") or ""),
                f"{float(row.get('confidence') or 0.0):.2f}",
            )
        console.print(table)

    @identity_app.command("person-observations")
    def person_observations_cmd(
        person_id: str = typer.Argument(..., help="Canonical person_id"),
        observation_type: str = typer.Option("", "--type", help="Optional observation type filter"),
        source_kind: str = typer.Option("", "--source-kind", help="Optional source kind filter"),
        limit: int = typer.Option(25, "--limit", min=1, max=200),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        payload = get_people_graph_service().people_observations(
            person_id,
            observation_type=observation_type.strip() or None,
            source_kind=source_kind.strip() or None,
            limit=limit,
        )
        if payload.get("error"):
            console.print(f"[red]{payload['error']}[/red]")
            raise typer.Exit(1)
        if json_out:
            console.print(JSON.from_data(payload))
            return
        rows = payload.get("observations") or []
        table = Table(title=f"Observations: {payload['display_name']}")
        table.add_column("Type", style="magenta")
        table.add_column("Source", style="cyan")
        table.add_column("Ref")
        table.add_column("Confidence", justify="right")
        for row in rows:
            table.add_row(
                str(row.get("observation_type") or ""),
                str(row.get("source_kind") or ""),
                str(row.get("source_ref") or ""),
                f"{float(row.get('confidence') or 0.0):.2f}",
            )
        console.print(table)

    @identity_app.command("people-candidates")
    def people_candidates_cmd(
        status: str = typer.Option("", "--status", help="Optional candidate status filter"),
        candidate_kind: str = typer.Option("", "--kind", help="Optional candidate kind filter"),
        source_kind: str = typer.Option("", "--source-kind", help="Optional source kind filter"),
        limit: int = typer.Option(25, "--limit", min=1, max=200),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        payload = get_people_graph_service().people_candidates(
            status=status.strip() or None,
            candidate_kind=candidate_kind.strip() or None,
            source_kind=source_kind.strip() or None,
            limit=limit,
        )
        if json_out:
            console.print(JSON.from_data(payload))
            return
        rows = payload.get("candidates") or []
        table = Table(title=f"People Candidates ({payload['status']})")
        table.add_column("Kind", style="magenta")
        table.add_column("Owner", style="yellow")
        table.add_column("Status", style="cyan")
        table.add_column("Priority", justify="right")
        table.add_column("Score", justify="right")
        table.add_column("Hints")
        for row in rows:
            table.add_row(
                str(row.get("candidate_kind") or ""),
                str(row.get("owner_text") or ""),
                str(row.get("status") or ""),
                f"{float((row.get('metadata_json') or {}).get('queue_priority') or 0.0):.2f}",
                f"{float(row.get('score') or 0.0):.2f}",
                str(row.get("llm_hint_summary") or ""),
            )
        console.print(table)

    @identity_app.command("people-candidate-decide")
    def people_candidate_decide_cmd(
        candidate_id: str = typer.Argument(..., help="Typed people candidate id"),
        decision: str = typer.Option(..., "--decision", help="approved|rejected|open"),
        matched_person_id: str = typer.Option(
            "", "--matched-person-id", help="Optional canonical person_id"
        ),
        notes: str = typer.Option("", "--notes", help="Optional review notes"),
        decided_by: str = typer.Option("", "--decided-by", help="Optional reviewer identity"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        payload = get_people_graph_service().people_candidate_decide(
            candidate_id,
            decision=decision,
            matched_person_id=matched_person_id.strip() or None,
            decision_notes=notes.strip() or None,
            decided_by=decided_by.strip() or None,
        )
        if payload.get("error"):
            console.print(f"[red]{payload['error']}[/red]")
            raise typer.Exit(1)
        if json_out:
            console.print(JSON.from_data(payload))
            return
        suffix = ""
        applied = payload.get("applied_identity_hints") or {}
        applied_aliases = [
            str(value) for value in (applied.get("applied_aliases") or []) if str(value).strip()
        ]
        if applied_aliases:
            suffix = f" aliases={', '.join(applied_aliases)}"
        console.print(
            f"[green]Candidate updated:[/green] {payload['candidate_id']} -> {payload['status']}{suffix}"  # noqa: E501
        )

    @identity_app.command("unresolved-owners")
    def unresolved_owners_cmd(
        limit: int = typer.Option(25, "--limit", min=1, max=200),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        rows = get_people_graph_service().unresolved_owners(limit=limit)
        if json_out:
            console.print(JSON.from_data({"rows": rows}))
            return
        table = Table(title="Unresolved Owners")
        table.add_column("Type", style="magenta")
        table.add_column("Task ID", style="cyan")
        table.add_column("Title")
        table.add_column("Owner", style="yellow")
        table.add_column("Due")
        for row in rows:
            table.add_row(
                row["task_type"],
                row["task_id"],
                row["title"],
                row["owner"],
                str(row.get("due_at") or ""),
            )
        console.print(table)

    @identity_app.command("people-sync")
    def people_sync_cmd(
        source: str = typer.Option("all", "--source", help="all|tasks|meetings|apple"),
        limit: int = typer.Option(50, "--limit", min=1, max=500),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        people = get_people_graph_service()
        settings = get_settings()
        work_db_path = resolve_db_path(settings.paths.db_path, StateDatabase.WORK)
        knowledge_db_path = resolve_db_path(settings.paths.db_path, StateDatabase.KNOWLEDGE)
        summary: dict[str, object] = {"source": source}

        if source in {"all", "tasks"}:
            agent_store = AgentTaskStore(work_db_path)
            project_store = ProjectStore(work_db_path)
            agent_rows = [
                people.sync_from_agent_task(task) for task in agent_store.list(limit=limit)
            ]
            scheduled_rows = [
                people.sync_from_scheduled_task(
                    ScheduledTask(
                        task_id=str(row["task_id"]),
                        title=str(row["title"]),
                        status=str(row["status"]),
                        priority=str(row["priority"]),
                        due_date=row["due_date"],
                        recurrence=row["recurrence"],
                        project_id=row["project_id"],
                        owner=str(row.get("owner") or ""),
                        owner_person_id=str(row.get("owner_person_id") or "") or None,
                        created_at=str(row["created_at"]),
                    )
                )
                for row in project_store.list_tasks()[:limit]
            ]
            summary["tasks"] = {
                "agent_tasks": len(agent_rows),
                "scheduled_tasks": len(scheduled_rows),
                "linked": sum(1 for row in [*agent_rows, *scheduled_rows] if row.get("linked")),
            }

        if source in {"all", "meetings"}:
            vault_root = settings.paths.vault
            note_paths = []
            for pattern in (
                "00_inbox/meeting_*.md",
                "03_decisions/meeting_*.md",
                "meetings/**/*.md",
            ):
                note_paths.extend(vault_root.glob(pattern))
            synced = [people.sync_from_meeting_note(path) for path in sorted(note_paths)[:limit]]
            summary["meetings"] = {
                "notes": len(synced),
                "linked": sum(item["linked_owners"] for item in synced),
            }

        if source in {"all", "apple"}:
            mail_rows = AppleMailIndexStore(knowledge_db_path).search("", limit=limit)
            apple_service = get_apple_service()
            events = apple_service.list_upcoming_events(
                start=datetime.now(UTC) - timedelta(days=30),
                end=datetime.now(UTC) + timedelta(days=30),
                limit=limit,
            ).events
            summary["apple"] = {
                "mail": people.sync_apple_messages(mail_rows),
                "calendar": people.sync_apple_events(events),
            }

        if json_out:
            console.print(JSON.from_data(summary))
            return
        console.print(JSON(json.dumps(summary, indent=2)))

    @identity_app.command("people-reconcile")
    def people_reconcile_cmd(
        limit: int = typer.Option(200, "--limit", min=1, max=1000),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        payload = get_people_graph_service().people_reconcile(limit=limit)
        if json_out:
            console.print(JSON.from_data(payload))
            return
        console.print(
            f"[green]People reconciliation complete:[/green] scanned={payload['scanned']} reconciled={payload['reconciled']}"  # noqa: E501
        )

    @identity_app.command("people-prune")
    def people_prune_cmd(
        apply: bool = typer.Option(False, "--apply", help="Delete the matched rows"),
        limit: int = typer.Option(500, "--limit", min=1, max=5000),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        payload = get_people_graph_service().people_prune(apply=apply, limit=limit)
        if json_out:
            console.print(JSON.from_data(payload))
            return
        rows = payload.get("rows") or []
        table = Table(title="People Pruned" if apply else "People Prune Dry-Run")
        table.add_column("Person ID", style="cyan")
        table.add_column("Name", style="green")
        table.add_column("Sources")
        table.add_column("Reason")
        for row in rows:
            table.add_row(
                str(row.get("person_id") or ""),
                str(row.get("display_name") or ""),
                ", ".join(str(value) for value in (row.get("source_kinds") or [])),
                "; ".join(str(value) for value in (row.get("reasons") or [])),
            )
        console.print(table)
        console.print(
            "Candidates: "
            f"{payload['candidate_count']}  |  "
            f"deleted people: {payload['deleted_people']}  |  "
            f"deleted graph nodes: {payload['deleted_graph_nodes']}  |  "
            f"deleted graph edges: {payload['deleted_graph_edges']}"
        )
        if not apply:
            console.print("[dim]Add --apply to delete the matched stale rows.[/dim]")
