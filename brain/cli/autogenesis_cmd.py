"""CLI commands for the Autogenesis Protocol (AGP).

Commands:
    sb agp list                     — list every registered resource
    sb agp show <type> <name>       — show a resource's latest record
    sb agp versions <type> <name>   — show lineage for a resource
    sb agp contract <type>          — render skills.md-style contract
    sb agp rollback <type> <name> <version>  — restore to a prior version
    sb agp tune                     — run the AutoTune SEPL loop once
"""

from __future__ import annotations

import json
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from brain.autogenesis import EntityType, get_default_registry
from brain.autogenesis.rspl.contracts import render_contract

_rc = Console()


def _entity_type(value: str) -> EntityType:
    try:
        return EntityType(value)
    except ValueError as exc:
        choices = ", ".join(t.value for t in EntityType)
        raise typer.BadParameter(f"unknown type '{value}'. Use one of: {choices}") from exc


def register(app: typer.Typer) -> None:
    @app.command("list")
    def list_cmd(
        type_: str = typer.Option(None, "--type", help="Filter by entity type"),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """List every registered resource across all RSPL types."""
        registry = get_default_registry()
        rows: list[dict[str, str]] = []
        types = [_entity_type(type_)] if type_ else list(EntityType)
        for t in types:
            for name in registry.list_names(t):
                latest = registry.version_manager.latest(t, name)
                if latest is None:
                    continue
                rows.append(
                    {
                        "type": t.value,
                        "name": name,
                        "version": latest.version,
                        "trainable": str(latest.trainable),
                        "description": latest.entity.description[:60],
                    }
                )
        if json_out:
            _rc.print_json(data=rows)
            return
        table = Table(title="AGP resources")
        for col in ("type", "name", "version", "trainable", "description"):
            table.add_column(col)
        for row in rows:
            table.add_row(
                *[row[c] for c in ("type", "name", "version", "trainable", "description")]
            )
        _rc.print(table)

    @app.command("show")
    def show_cmd(
        type_: str = typer.Argument(..., help="Entity type (prompt|tool|mem|agent|env)"),
        name: str = typer.Argument(..., help="Resource name"),
        version: str = typer.Option(None, "--version", help="Specific version"),
        json_out: bool = typer.Option(False, "--json", help="JSON output"),
    ) -> None:
        """Show the latest (or a specific) record for a resource."""
        t = _entity_type(type_)
        registry = get_default_registry()
        try:
            record = registry.get_info(t, name, version=version)
        except KeyError as exc:
            raise typer.Exit(code=1) from exc
        if json_out:
            _rc.print_json(data=record.to_dict())
            return
        _rc.print(f"[bold]{t.value}/{name}[/] @ {record.version}")
        if record.entity.description:
            _rc.print(record.entity.description)
        _rc.print(f"  impl={record.impl_descriptor}")
        _rc.print(f"  parent={record.parent_version}  tags={record.tags}")
        _rc.print("  schemas:")
        _rc.print(json.dumps(record.exported_schemas, indent=2, default=str))

    @app.command("versions")
    def versions_cmd(
        type_: str = typer.Argument(...),
        name: str = typer.Argument(...),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Show full version lineage for a resource."""
        t = _entity_type(type_)
        registry = get_default_registry()
        lineage = registry.lineage(t, name)
        if json_out:
            _rc.print_json(data=[r.to_dict() for r in lineage])
            return
        if not lineage:
            _rc.print(f"[yellow]no lineage for {t.value}/{name}[/]")
            return
        table = Table(title=f"{t.value}/{name} lineage ({len(lineage)} versions)")
        for col in ("version", "parent", "tags", "created_at"):
            table.add_column(col)
        for record in lineage:
            table.add_row(
                record.version,
                record.parent_version or "",
                ",".join(record.tags),
                f"{record.created_at:.0f}",
            )
        _rc.print(table)

    @app.command("contract")
    def contract_cmd(
        type_: str = typer.Argument(...),
        out: Path = typer.Option(None, "--out", help="Write to file instead of stdout"),
    ) -> None:
        """Render skills.md-style contract for an entity type."""
        t = _entity_type(type_)
        registry = get_default_registry()
        markdown = render_contract(registry.manager(t))
        if out:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(markdown, encoding="utf-8")
            _rc.print(f"[green]wrote contract[/] → {out}")
            return
        _rc.print(markdown)

    @app.command("rollback")
    def rollback_cmd(
        type_: str = typer.Argument(...),
        name: str = typer.Argument(...),
        version: str = typer.Argument(..., help="Version string to restore (e.g. v1.2.0)"),
        yes: bool = typer.Option(False, "--yes", help="Skip confirmation"),
    ) -> None:
        """Restore a prior version (writes a new version pointing to old content)."""
        t = _entity_type(type_)
        if not yes:
            _rc.print(
                f"[yellow]About to restore {t.value}/{name} to {version}.[/] "
                "This creates a NEW version copying the old payload."
            )
            if not typer.confirm("Continue?"):
                raise typer.Exit(code=1)
        registry = get_default_registry()
        record = registry.restore(t, name, version)
        _rc.print(
            f"[green]restored[/] {t.value}/{name} → new version {record.version} "
            f"(parent={record.parent_version})"
        )

    @app.command("tune")
    def tune_cmd(
        threshold: float = typer.Option(
            0.6, "--threshold", help="Accept threshold on quality_score"
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Run one AutoTune SEPL iteration and (conditionally) commit new config."""
        from brain.antahkarana.autotune import AutoTuneEngine
        from brain.antahkarana.config import AntahkaranaConfig
        from brain.autogenesis.bridges import AutoTuneObjective, AutoTuneOptimizer
        from brain.autogenesis.bridges.autotune_bridge import (
            ANTAHKARANA_RESOURCE_NAME,
            ensure_antahkarana_resource,
        )
        from brain.autogenesis.sepl.loop import EvolutionaryLoop
        from brain.autogenesis.sepl.spaces import Objective, Trace
        from brain.cli._factory import get_settings

        settings = get_settings()
        cfg = AntahkaranaConfig()
        registry = get_default_registry()
        ensure_antahkarana_resource(registry, cfg)

        engine = AutoTuneEngine(cfg)
        optimizer = AutoTuneOptimizer(
            engine,
            db_path=str(settings.paths.antahkarana_db_path),
        )
        evaluator = AutoTuneObjective(optimizer, accept_threshold=threshold)

        loop = EvolutionaryLoop(
            registry,
            improve=optimizer,
            evaluate=evaluator,
        )
        report = loop.run(
            objective=Objective(
                task="autotune antahkarana salience weights",
                metrics=["quality_score"],
                rubric="higher quality_score = better calibration",
            ),
            trace=Trace(run_id="sb-agp-tune"),
            scope_names=[(EntityType.MEM, ANTAHKARANA_RESOURCE_NAME)],
        )
        payload = report.to_dict()
        if json_out:
            _rc.print_json(data=payload)
            return
        _rc.print(f"[bold]status[/]={report.status}  delta={report.delta:+.4f}")
        _rc.print(
            f"baseline={report.baseline.score:.3f} → evaluation={report.evaluation.score:.3f}"
        )
        if report.committed:
            for rec in report.committed:
                _rc.print(f"  [green]committed[/] {rec.type.value}/{rec.name} → {rec.version}")
        else:
            _rc.print("  [yellow]no commit[/] — calibration did not beat threshold")


__all__ = ["register"]
