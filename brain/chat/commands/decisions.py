"""The /decisions slash command with all subcommands."""

from __future__ import annotations

import json
from typing import Any

from rich.json import JSON
from rich.table import Table

from .base import CommandContext


class DecisionsCommand:
    name = "decisions"
    aliases: tuple[str, ...] = ()
    help_text = "/decisions <emit|records|show|keys|stats|namespaces> ..."

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "emit": {
                "--key": None,
                "--version": None,
                "--subject-ids": None,
                "--output": None,
                "--confidence": None,
                "--reason-codes": None,
                "--status": None,
                "--run-id": None,
            },
            "records": {
                "--key": None,
                "--limit": None,
                "--since": None,
            },
            "show": None,
            "keys": None,
            "stats": None,
            "namespaces": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        from brain.decisions import RuntimeDecisionStore
        from brain.decisions.namespace import list_namespaces

        if len(tokens) < 2:
            ctx.console.print(
                "[red]Usage:[/red] /decisions <emit|records|show|keys|stats|namespaces> ..."
            )
            return False
        subcommand = tokens[1].lower()
        store = RuntimeDecisionStore(ctx.settings.paths.db_path)

        if subcommand == "emit":
            self._emit(tokens, ctx, store)
        elif subcommand == "records":
            self._records(tokens, ctx, store)
        elif subcommand == "show":
            self._show(tokens, ctx, store)
        elif subcommand == "keys":
            self._keys(ctx, store)
        elif subcommand == "stats":
            self._stats(tokens, ctx, store)
        elif subcommand == "namespaces":
            ns = list_namespaces()
            ctx.console.print(JSON(json.dumps(ns, indent=2)))
        else:
            ctx.console.print(
                "[red]Usage:[/red] /decisions <emit|records|show|keys|stats|namespaces> ..."
            )
        return False

    def _emit(self, tokens: list[str], ctx: CommandContext, store: Any) -> None:
        from brain.decisions import RuntimeDecisionRecord

        args = tokens[2:]
        key: str | None = None
        version = "1.0.0"
        subject_ids: str | None = None
        output: str | None = None
        confidence = 1.0
        reason_codes: str | None = None
        status_val = "DECIDED"
        run_id: str | None = None
        i = 0
        while i < len(args):
            flag = args[i]
            if flag == "--key" and i + 1 < len(args):
                key = args[i + 1]
                i += 2
                continue
            if flag == "--version" and i + 1 < len(args):
                version = args[i + 1]
                i += 2
                continue
            if flag == "--subject-ids" and i + 1 < len(args):
                subject_ids = args[i + 1]
                i += 2
                continue
            if flag == "--output" and i + 1 < len(args):
                output = args[i + 1]
                i += 2
                continue
            if flag == "--confidence" and i + 1 < len(args):
                try:
                    confidence = float(args[i + 1])
                except ValueError:
                    ctx.console.print("[red]--confidence must be a number[/red]")
                    return
                i += 2
                continue
            if flag == "--reason-codes" and i + 1 < len(args):
                reason_codes = args[i + 1]
                i += 2
                continue
            if flag == "--status" and i + 1 < len(args):
                status_val = args[i + 1]
                i += 2
                continue
            if flag == "--run-id" and i + 1 < len(args):
                run_id = args[i + 1]
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag:[/red] {flag}")
            return
        if not key:
            ctx.console.print("[red]--key is required[/red]")
            return
        record = RuntimeDecisionRecord(
            decision_key=key,
            decision_version=version,
            status=status_val,
            subject_ids=json.loads(subject_ids) if subject_ids else [],
            output=json.loads(output) if output else {},
            confidence=confidence,
            rationale={"reason_codes": reason_codes.split(",") if reason_codes else []},
            lineage={"run_id": run_id} if run_id else {},
        )
        rid = store.emit(record, event_log=ctx.event_log)
        ctx.console.print(f"[green]Emitted:[/green] {rid}")

    def _records(self, tokens: list[str], ctx: CommandContext, store: Any) -> None:
        args = tokens[2:]
        key_filter: str | None = None
        limit = 50
        since: str | None = None
        i = 0
        while i < len(args):
            flag = args[i]
            if flag == "--key" and i + 1 < len(args):
                key_filter = args[i + 1]
                i += 2
                continue
            if flag == "--limit" and i + 1 < len(args):
                try:
                    limit = int(args[i + 1])
                except ValueError:
                    ctx.console.print("[red]--limit must be an integer[/red]")
                    return
                i += 2
                continue
            if flag == "--since" and i + 1 < len(args):
                since = args[i + 1]
                i += 2
                continue
            ctx.console.print(f"[red]Unknown flag:[/red] {flag}")
            return
        rows = store.query(decision_key=key_filter, limit=limit, since=since)
        if not rows:
            ctx.console.print("[dim]No runtime decision records found.[/dim]")
            return
        table = Table(title="Runtime Decision Records")
        table.add_column("Record ID", style="cyan")
        table.add_column("Key", style="white")
        table.add_column("Status", style="green")
        table.add_column("Confidence", style="yellow")
        table.add_column("Timestamp", style="dim")
        for r in rows:
            table.add_row(
                r["record_id"],
                r["decision_key"],
                r["status"],
                str(r["confidence"]),
                r["timestamp"][:19],
            )
        ctx.console.print(table)

    def _show(self, tokens: list[str], ctx: CommandContext, store: Any) -> None:
        if len(tokens) != 3:
            ctx.console.print("[red]Usage:[/red] /decisions show <record_id>")
            return
        rec = store.get(tokens[2])
        if rec is None:
            ctx.console.print(f"[red]Record not found:[/red] {tokens[2]}")
            return
        ctx.console.print(JSON(json.dumps(rec.to_dict(), indent=2)))

    def _keys(self, ctx: CommandContext, store: Any) -> None:
        keys = store.list_keys()
        if not keys:
            ctx.console.print("[dim]No decision keys recorded yet.[/dim]")
            return
        for k in keys:
            ctx.console.print(k)

    def _stats(self, tokens: list[str], ctx: CommandContext, store: Any) -> None:
        if len(tokens) != 3:
            ctx.console.print("[red]Usage:[/red] /decisions stats <decision_key>")
            return
        s = store.stats(tokens[2])
        ctx.console.print(JSON(json.dumps(s, indent=2)))
