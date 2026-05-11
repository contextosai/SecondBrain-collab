"""Context graph commands."""

import hashlib
import json
from pathlib import Path
from typing import Optional

import typer
from rich.panel import Panel
from rich.table import Table

from brain.cli._factory import _ensure_initialized, console, get_event_log, get_graph_store
from brain.graph import ContextGraphBuilder


def _structured_node_id(node_type: str, stable_id: str) -> str:
    digest = hashlib.sha1(f"{node_type}:{stable_id}".encode("utf-8")).hexdigest()[:12]
    return f"{node_type.lower()}_{digest}"


def _structured_edge_id(from_node_id: str, to_node_id: str, edge_type: str, evidence: str) -> str:
    digest = hashlib.sha1(
        f"{from_node_id}:{to_node_id}:{edge_type}:{evidence}".encode("utf-8")
    ).hexdigest()[:14]
    return f"edge_{digest}"


def _enrich_graph_from_structured_state() -> dict[str, int]:
    from brain.actions import GovernedActionStore
    from brain.decisions.catalog import DecisionCatalog
    from brain.graph.models import GraphEdge, GraphNode
    from brain.projects.store import ProjectStore

    settings = _ensure_initialized()
    store = get_graph_store()
    project_store = ProjectStore(settings.paths.db_path)
    action_store = GovernedActionStore(settings.paths.db_path)
    decision_catalog = DecisionCatalog(settings.paths.db_path)

    projects = project_store.list_projects()
    commitments = project_store.list_commitments()
    decisions = decision_catalog.list(limit=200)
    actions = action_store.list_actions(limit=200)

    project_name_to_id = {
        str(row.get("name") or "").strip().lower(): str(row.get("project_id") or "")
        for row in projects
        if row.get("name") and row.get("project_id")
    }
    project_nodes: dict[str, str] = {}
    decision_nodes: dict[str, str] = {}
    commitment_nodes: dict[str, str] = {}
    action_nodes: dict[str, str] = {}
    node_count = 0
    edge_count = 0

    for project in projects:
        project_id = str(project.get("project_id") or "")
        if not project_id:
            continue
        node = GraphNode(
            node_id=_structured_node_id("Project", project_id),
            node_type="Project",
            name=str(project.get("name") or project_id),
            metadata={
                "project_id": project_id,
                "status": project.get("status"),
                "priority": project.get("priority"),
                "deadline": project.get("deadline"),
            },
        )
        store.upsert_node(node)
        project_nodes[project_id] = node.node_id
        node_count += 1

    for decision in decisions:
        decision_id = str(decision.get("decision_id") or "")
        if not decision_id:
            continue
        node = GraphNode(
            node_id=_structured_node_id("Decision", decision_id),
            node_type="Decision",
            name=str(decision.get("title") or decision_id),
            source_path=str(decision.get("source_path") or ""),
            metadata={
                "decision_id": decision_id,
                "project": decision.get("project"),
                "line_no": decision.get("line_no"),
            },
        )
        store.upsert_node(node)
        decision_nodes[decision_id] = node.node_id
        node_count += 1
        project_id = project_name_to_id.get(str(decision.get("project") or "").strip().lower())
        if project_id and project_id in project_nodes:
            store.upsert_edge(
                GraphEdge(
                    edge_id=_structured_edge_id(
                        project_nodes[project_id], node.node_id, "has_decision", decision_id
                    ),
                    from_node_id=project_nodes[project_id],
                    to_node_id=node.node_id,
                    edge_type="has_decision",
                    evidence_path=str(decision.get("source_path") or ""),
                    evidence_line=int(decision.get("line_no") or 0) or None,
                )
            )
            edge_count += 1

    for commitment in commitments:
        commitment_id = str(commitment.get("commitment_id") or "")
        if not commitment_id:
            continue
        node = GraphNode(
            node_id=_structured_node_id("Commitment", commitment_id),
            node_type="Commitment",
            name=str(commitment.get("title") or commitment_id),
            source_path=str(commitment.get("origin_ref") or ""),
            metadata={
                "commitment_id": commitment_id,
                "status": commitment.get("status"),
                "priority": commitment.get("priority"),
                "due_date": commitment.get("due_date"),
                "owner": commitment.get("owner"),
                "project_id": commitment.get("project_id"),
            },
        )
        store.upsert_node(node)
        commitment_nodes[commitment_id] = node.node_id
        node_count += 1
        project_id = str(commitment.get("project_id") or "")
        if project_id and project_id in project_nodes:
            store.upsert_edge(
                GraphEdge(
                    edge_id=_structured_edge_id(
                        project_nodes[project_id],
                        node.node_id,
                        "has_commitment",
                        commitment_id,
                    ),
                    from_node_id=project_nodes[project_id],
                    to_node_id=node.node_id,
                    edge_type="has_commitment",
                    evidence_path=str(commitment.get("origin_ref") or ""),
                )
            )
            edge_count += 1

    for action in actions:
        action_id = str(action.get("action_id") or "")
        if not action_id:
            continue
        metadata = action.get("metadata") or {}
        node = GraphNode(
            node_id=_structured_node_id("Action", action_id),
            node_type="Action",
            name=str(action.get("title") or action_id),
            source_path=str(action.get("source_ref") or ""),
            metadata={
                "action_id": action_id,
                "action_type": action.get("action_type"),
                "status": action.get("status"),
                "approval_status": action.get("approval_status"),
                "target": action.get("target"),
            },
        )
        store.upsert_node(node)
        action_nodes[action_id] = node.node_id
        node_count += 1

        commitment_id = str(metadata.get("commitment_id") or action.get("source_ref") or "")
        if commitment_id and commitment_id in commitment_nodes:
            store.upsert_edge(
                GraphEdge(
                    edge_id=_structured_edge_id(
                        commitment_nodes[commitment_id], node.node_id, "governed_by", action_id
                    ),
                    from_node_id=commitment_nodes[commitment_id],
                    to_node_id=node.node_id,
                    edge_type="governed_by",
                    evidence_path=str(action.get("source_ref") or ""),
                )
            )
            edge_count += 1

        project_id = str(metadata.get("project_id") or "")
        if project_id and project_id in project_nodes:
            store.upsert_edge(
                GraphEdge(
                    edge_id=_structured_edge_id(
                        project_nodes[project_id], node.node_id, "has_action", action_id
                    ),
                    from_node_id=project_nodes[project_id],
                    to_node_id=node.node_id,
                    edge_type="has_action",
                    evidence_path=str(action.get("source_ref") or ""),
                )
            )
            edge_count += 1

    for decision in decisions:
        decision_id = str(decision.get("decision_id") or "")
        decision_node_id = decision_nodes.get(decision_id)
        if not decision_node_id:
            continue
        decision_project_id = project_name_to_id.get(
            str(decision.get("project") or "").strip().lower()
        )
        decision_source = str(decision.get("source_path") or "")
        for commitment in commitments:
            commitment_id = str(commitment.get("commitment_id") or "")
            commitment_node_id = commitment_nodes.get(commitment_id)
            if not commitment_node_id:
                continue
            same_project = bool(decision_project_id) and decision_project_id == str(
                commitment.get("project_id") or ""
            )
            same_source = decision_source and decision_source == str(
                commitment.get("origin_ref") or ""
            )
            if not (same_project or same_source):
                continue
            store.upsert_edge(
                GraphEdge(
                    edge_id=_structured_edge_id(
                        decision_node_id,
                        commitment_node_id,
                        "influences",
                        f"{decision_id}:{commitment_id}",
                    ),
                    from_node_id=decision_node_id,
                    to_node_id=commitment_node_id,
                    edge_type="influences",
                    evidence_path=decision_source or str(commitment.get("origin_ref") or ""),
                )
            )
            edge_count += 1

    counts = store.counts()
    return {
        "projects": len(projects),
        "decisions": len(decisions),
        "commitments": len(commitments),
        "actions": len(actions),
        "nodes_upserted": node_count,
        "edges_upserted": edge_count,
        "graph_nodes": counts["nodes"],
        "graph_edges": counts["edges"],
    }


def register(graph_app: typer.Typer) -> None:
    @graph_app.command("build")
    def graph_build(
        path: Optional[Path] = typer.Option(None, "--path", help="Vault path to build graph from"),
    ):
        """Build local context graph from markdown vault content."""
        settings = _ensure_initialized()
        vault_path = path or settings.paths.vault
        store = get_graph_store()
        builder = ContextGraphBuilder(store=store, vault_path=vault_path)
        event_log = get_event_log()
        with console.status("[bold green]Building graph..."):
            stats = builder.build()
        console.print(
            f"[green]Graph build complete.[/green] files={stats['files']} nodes={stats['nodes']} edges={stats['edges']}"  # noqa: E501
        )
        event_log.log_event(
            event_type="graph.build",
            actor="user",
            inputs={"path": str(vault_path)},
            outputs=stats,
            status="completed",
        )

    @graph_app.command("enrich")
    def graph_enrich(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Enrich the graph from structured decisions, projects, commitments, and actions."""
        with console.status("[bold green]Enriching graph from structured state..."):
            stats = _enrich_graph_from_structured_state()
        if json_out:
            typer.echo(json.dumps(stats, indent=2))
            return
        console.print(
            "[green]Graph enrichment complete.[/green] "
            f"projects={stats['projects']} decisions={stats['decisions']} "
            f"commitments={stats['commitments']} actions={stats['actions']} "
            f"nodes={stats['graph_nodes']} edges={stats['graph_edges']}"
        )
        get_event_log().log_event(
            event_type="graph.enrich",
            actor="user",
            inputs={},
            outputs=stats,
            status="completed",
        )

    @graph_app.command("query")
    def graph_query(
        query: str = typer.Argument(
            ..., help="Simple graph query. Example: type:Decision or keyword"
        ),
        limit: int = typer.Option(25, "--limit", help="Maximum rows"),
    ):
        """Query local context graph."""
        store = get_graph_store()
        rows = store.query_nodes(query, limit=limit)
        if not rows:
            console.print("[dim]No graph nodes matched.[/dim]")
            return
        table = Table(title=f"Graph query: {query}")
        table.add_column("Node ID", style="cyan")
        table.add_column("Type", style="magenta")
        table.add_column("Name", style="white")
        table.add_column("Source", style="dim")
        for row in rows:
            table.add_row(
                row["node_id"], row["node_type"], row["name"], row.get("source_path") or ""
            )
        console.print(table)
        get_event_log().log_event(
            event_type="graph.query",
            actor="user",
            inputs={"query": query, "limit": limit},
            outputs={"count": len(rows)},
            status="completed",
        )

    @graph_app.command("show")
    def graph_show(
        node_id: str = typer.Argument(..., help="Node ID to inspect"),
    ):
        """Show a graph node with neighbors."""
        store = get_graph_store()
        node = store.get_node_with_neighbors(node_id)
        if node is None:
            console.print(f"[red]Node not found:[/red] {node_id}")
            raise typer.Exit(1)
        console.print(
            Panel(f"{node['node_type']}: {node['name']}\nsource: {node.get('source_path') or '-'}")
        )
        neighbors = node.get("neighbors", [])
        if neighbors:
            table = Table(title="Neighbors")
            table.add_column("Edge", style="yellow")
            table.add_column("Neighbor Type", style="magenta")
            table.add_column("Neighbor", style="cyan")
            table.add_column("Evidence", style="dim")
            for edge in neighbors:
                ev = f"{edge.get('evidence_path') or ''}:{edge.get('evidence_line') or ''}".strip(
                    ":"
                )
                table.add_row(edge["edge_type"], edge["neighbor_type"], edge["neighbor_name"], ev)
            console.print(table)
        get_event_log().log_event(
            event_type="graph.show",
            actor="user",
            inputs={"node_id": node_id},
            outputs={"neighbor_count": len(neighbors)},
            status="completed",
        )
