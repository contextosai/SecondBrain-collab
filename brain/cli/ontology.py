"""Ontology, glossary, and schema commands."""

import json
from typing import Optional

import typer
from rich.json import JSON

from brain.cli._factory import (
    console,
    get_glossary_registry,
    get_ontology_registry,
    get_ontology_service,
    get_schema_registry,
)
from brain.ontology import ENTITY_SEEDS, GLOSSARY_SEEDS, RELATION_SEEDS


def register(ontology_app: typer.Typer, schema_app: typer.Typer) -> None:
    @ontology_app.command("seed")
    def ontology_seed():
        """Seed all entity types, relations, and glossary terms from canonical definitions."""
        reg = get_ontology_registry()
        glossary = get_glossary_registry()

        for e in ENTITY_SEEDS:
            reg.upsert_entity(e["entity_type"], e["description"], e.get("attributes"))

        for r in RELATION_SEEDS:
            reg.upsert_relation(
                r["relation_type"], r["from_entity_type"], r["to_entity_type"], r["description"]
            )

        for g in GLOSSARY_SEEDS:
            glossary.upsert_term(
                g["canonical_id"], g["term"], g.get("aliases", []), g.get("definition", "")
            )

        console.print(
            f"[green]Seeded ontology:[/green] {len(ENTITY_SEEDS)} entities, "
            f"{len(RELATION_SEEDS)} relations, {len(GLOSSARY_SEEDS)} glossary terms."
        )

    @ontology_app.command("list")
    def ontology_list():
        """List all registered entity types and relations."""
        reg = get_ontology_registry()
        payload = {"entities": reg.list_entities(), "relations": reg.list_relations()}
        console.print(JSON(json.dumps(payload, indent=2)))

    @ontology_app.command("show")
    def ontology_show(entity_type: str = typer.Argument(...)):
        """Show details for a single entity type including its relations."""
        reg = get_ontology_registry()
        entity = reg.get_entity(entity_type)
        if not entity:
            console.print(f"[red]Entity type not found:[/red] {entity_type}")
            raise typer.Exit(1)
        relations = reg.relations_for(entity_type)
        payload = {"entity": entity, "relations": relations}
        console.print(JSON(json.dumps(payload, indent=2)))

    @ontology_app.command("glossary-add")
    def glossary_add(
        canonical_id: str = typer.Argument(...),
        term: str = typer.Argument(...),
        definition: str = typer.Option("", "--definition"),
        aliases: str = typer.Option("", "--aliases", help="Comma-separated aliases"),
    ):
        """Add or update a single glossary term."""
        alias_list = [a.strip() for a in aliases.split(",") if a.strip()]
        get_glossary_registry().upsert_term(canonical_id, term, alias_list, definition)
        console.print(f"[green]Added glossary term:[/green] {canonical_id}")

    @ontology_app.command("glossary-list")
    def glossary_list():
        """List all glossary terms."""
        rows = get_glossary_registry().list_terms()
        console.print(JSON(json.dumps(rows, indent=2)))

    @ontology_app.command("glossary-search")
    def glossary_search(term: str = typer.Argument(...), limit: int = typer.Option(20, "--limit")):
        """Search glossary by term or alias."""
        rows = get_glossary_registry().search(term, limit=limit)
        console.print(JSON(json.dumps(rows, indent=2)))

    @ontology_app.command("stats")
    def ontology_stats():
        """Print entity_types, relation_types, and glossary_terms counts as JSON."""
        svc = get_ontology_service()
        entity_types = len(svc.valid_entity_types())
        relation_types = len(svc.valid_relation_types())
        glossary_terms = len(get_glossary_registry().list_terms())
        payload = {
            "entity_types": entity_types,
            "relation_types": relation_types,
            "glossary_terms": glossary_terms,
        }
        console.print(JSON(json.dumps(payload, indent=2)))

    @ontology_app.command("context")
    def ontology_context():
        """Print the schema prompt context for LLM injection."""
        svc = get_ontology_service()
        console.print(svc.schema_prompt_context())

    @ontology_app.command("graph")
    def ontology_graph(
        entity: Optional[str] = typer.Option(
            None, "--entity", help="Filter to a specific entity type"
        ),
    ):
        """Print relation graph, optionally filtered to a single entity type."""
        reg = get_ontology_registry()
        if entity:
            relations = reg.relations_for(entity)
            for r in relations:
                if r["from_entity_type"] == entity:
                    console.print(f"{entity} --[{r['relation_type']}]--> {r['to_entity_type']}")
                else:
                    console.print(f"{r['from_entity_type']} --[{r['relation_type']}]--> {entity}")
        else:
            relations = reg.list_relations()
            for r in relations:
                console.print(
                    f"{r['from_entity_type']} --[{r['relation_type']}]--> {r['to_entity_type']}"
                )

    # --- Schema commands ---

    @schema_app.command("register")
    def schema_register(
        namespace: str = typer.Argument(...),
        version: int = typer.Option(..., "--version"),
        schema_json: str = typer.Option("{}", "--schema-json"),
    ):
        schema = json.loads(schema_json)
        schema_id = get_schema_registry().register(
            namespace=namespace, version=version, schema=schema
        )
        console.print(f"[green]Registered schema:[/green] {schema_id}")

    @schema_app.command("deprecate")
    def schema_deprecate(
        schema_id: str = typer.Argument(...),
        replacement_schema_id: Optional[str] = typer.Option(None, "--replacement"),
    ):
        get_schema_registry().deprecate(
            schema_id=schema_id, replacement_schema_id=replacement_schema_id
        )
        console.print(f"[yellow]Deprecated schema:[/yellow] {schema_id}")

    @schema_app.command("list")
    def schema_list(namespace: Optional[str] = typer.Option(None, "--namespace")):
        """List all registered schemas, optionally filtered by namespace."""
        rows = get_schema_registry().list_schemas(namespace=namespace)
        console.print(JSON(json.dumps(rows, indent=2)))

    @schema_app.command("show")
    def schema_show(schema_id: str = typer.Argument(...)):
        row = get_schema_registry().get(schema_id)
        if not row:
            console.print("[red]Schema not found.[/red]")
            raise typer.Exit(1)
        console.print(JSON(json.dumps(row, indent=2)))
