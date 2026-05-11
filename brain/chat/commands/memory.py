"""The /memory slash command for governed memory operations."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rich.table import Table

from brain.memory import (
    Episode,
    EpisodicEvent,
    LongTermMemory,
    MemoryConsolidator,
    MemoryLink,
    MemoryPolicy,
    MemoryRetriever,
    MemorySemanticIndex,
    MemoryStore,
    WorkingMemoryItem,
    content_hash,
)

from .base import CommandContext, confirm_mutating_command
from .parsing import FlagSpec, parse_flags


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y", "on"}
    return False


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return {str(k): v for k, v in value.items()}
    return {}


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    return []


def _build_components(
    ctx: CommandContext,
) -> tuple[MemoryStore, MemoryRetriever, MemoryConsolidator, MemoryPolicy]:
    from brain.memory.indexes import resolve_persist_root

    semantic = MemorySemanticIndex(
        resolve_persist_root(ctx.settings) / "memory",
        model_name=ctx.settings.retrieval.embedding_model,
        fallback_model_names=list(ctx.settings.retrieval.embedding_fallback_models),
    )
    store = MemoryStore(
        ctx.settings.paths.db_path,
        event_log=ctx.event_log,
        semantic_index=semantic,
    )
    policy = MemoryPolicy(ctx.settings.memory)
    retriever = MemoryRetriever(
        store,
        policy=policy,
        semantic_index=semantic,
        token_budget=ctx.settings.memory.token_budget,
        topk_semantic=ctx.settings.memory.retrieval.topk_semantic,
        topk_fts=ctx.settings.memory.retrieval.topk_fts,
    )
    consolidator = MemoryConsolidator(
        store,
        policy=policy,
        dedup_sim_threshold=ctx.settings.memory.dedup.sim_threshold,
        ltm_budget=ctx.settings.memory.ltm_budget,
        embedding_backend=semantic.embedding_backend,
    )
    return store, retriever, consolidator, policy


def _build_export_payload(
    store: MemoryStore,
    *,
    category: str | None,
    status: str | None,
    include_working: bool,
    include_episodes: bool,
    limit: int,
) -> dict[str, Any]:
    memories = store.ltm_list(category=category, status=status, sort="created", limit=limit)
    memory_ids = {row.memory_id for row in memories}
    links = [
        row for row in store.link_list() if row.from_id in memory_ids or row.to_id in memory_ids
    ]
    payload: dict[str, Any] = {
        "version": 1,
        "exported_at": _utc_now(),
        "long_term_memories": [row.to_dict() for row in memories],
        "memory_links": [row.to_dict() for row in links],
        "working_memory": [],
        "episodes": [],
        "episodic_events": [],
    }
    if include_working:
        payload["working_memory"] = [row.to_dict() for row in store.wm_list_all(limit=limit)]
    if include_episodes:
        episodes = store.ep_list(session_id=None, since=None, until=None, limit=limit)
        payload["episodes"] = [row.to_dict() for row in episodes]
        payload["episodic_events"] = [row.to_dict() for row in store.ee_list_all(limit=limit)]
    payload["counts"] = {
        "long_term_memories": len(payload["long_term_memories"]),
        "memory_links": len(payload["memory_links"]),
        "working_memory": len(payload["working_memory"]),
        "episodes": len(payload["episodes"]),
        "episodic_events": len(payload["episodic_events"]),
    }
    return payload


def _render_export_markdown(payload: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# SecondBrain Memory Export")
    lines.append("")
    lines.append(f"- Exported at: {payload.get('exported_at', '')}")
    counts = _as_dict(payload.get("counts"))
    lines.append(f"- Long-term memories: {int(counts.get('long_term_memories', 0) or 0)}")
    lines.append(f"- Memory links: {int(counts.get('memory_links', 0) or 0)}")
    lines.append("")
    lines.append("## Long-Term Memories")
    for row in _as_list(payload.get("long_term_memories")):
        item = _as_dict(row)
        lines.append(
            f"- `{item.get('memory_id', '')}` [{item.get('status', '')}/{item.get('category', '')}] "  # noqa: E501
            f"{str(item.get('content', ''))}"
        )
    if not _as_list(payload.get("long_term_memories")):
        lines.append("- (none)")
    return "\n".join(lines).strip() + "\n"


class MemoryCommand:
    name = "memory"
    aliases: tuple[str, ...] = ()
    help_text = (
        "/memory <help|list|search|show|add|edit|merge|delete|pin|unpin|approve|stats|"
        "maintenance|consolidate|synthesize|decay|dedup|working|episodes|events|context|export|import>"
    )

    def __init__(self, ctx: CommandContext) -> None:
        _ = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        status_nodes = {"active": None, "pending": None, "deprecated": None}
        category_nodes = {
            "preference": None,
            "fact": None,
            "habit": None,
            "pattern": None,
            "entity_knowledge": None,
        }
        return {
            "help": None,
            "list": {
                "--category": category_nodes,
                "--status": status_nodes,
                "--sort": {"importance": None, "recency": None, "created": None, "updated": None},
                "--limit": None,
            },
            "search": {
                "--top-k": None,
                "--category": category_nodes,
                "--status": status_nodes,
            },
            "show": None,
            "add": {
                "--category": category_nodes,
                "--importance": None,
                "--pin": None,
                "--status": status_nodes,
                "--source-type": {
                    "user_stated": None,
                    "assistant_inferred": None,
                    "system_derived": None,
                },
                "--confidence": None,
                "--yes": None,
            },
            "edit": {
                "--content": None,
                "--category": category_nodes,
                "--status": status_nodes,
                "--importance": None,
                "--yes": None,
            },
            "merge": {"--yes": None},
            "delete": {"--yes": None},
            "pin": {"--yes": None},
            "unpin": {"--yes": None},
            "approve": {"--yes": None},
            "stats": None,
            "maintenance": {
                "--dry-run": None,
                "--lookback-days": None,
                "--min-repeats": None,
                "--older-than-days": None,
                "--yes": None,
            },
            "consolidate": {
                "--session-id": None,
                "--yes": None,
            },
            "synthesize": {
                "--lookback-days": None,
                "--min-repeats": None,
                "--dry-run": None,
                "--yes": None,
            },
            "decay": {
                "--older-than-days": None,
                "--dry-run": None,
                "--yes": None,
            },
            "dedup": {"--dry-run": None, "--yes": None},
            "working": {
                "--session-id": None,
            },
            "episodes": {
                "--session-id": None,
                "--since": None,
                "--until": None,
                "--limit": None,
            },
            "events": {
                "--episode-id": None,
                "--limit": None,
            },
            "context": {
                "--session-id": None,
                "--top-k": None,
                "--debug": None,
                "--json": None,
            },
            "export": {
                "--file": None,
                "--format": {"json": None, "markdown": None},
                "--category": category_nodes,
                "--status": status_nodes,
                "--include-working": None,
                "--include-episodes": None,
                "--limit": None,
            },
            "import": {
                "--dry-run": None,
                "--yes": None,
            },
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        if not ctx.settings.memory.enabled:
            ctx.console.print("[yellow]Memory subsystem is disabled in settings.[/yellow]")
            return False

        if len(tokens) == 1 or tokens[1] in {"help", "-h", "--help"}:
            self._print_help(ctx)
            return False

        action = tokens[1].lower()
        args = tokens[2:]
        handlers = {
            "list": self._list,
            "search": self._search,
            "show": self._show,
            "add": self._add,
            "edit": self._edit,
            "merge": self._merge,
            "delete": self._delete,
            "pin": self._pin,
            "unpin": self._unpin,
            "approve": self._approve,
            "stats": self._stats,
            "maintenance": self._maintenance,
            "consolidate": self._consolidate,
            "synthesize": self._synthesize,
            "decay": self._decay,
            "dedup": self._dedup,
            "working": self._working,
            "episodes": self._episodes,
            "events": self._events,
            "context": self._context,
            "export": self._export,
            "import": self._import,
        }
        handler = handlers.get(action)
        if handler is None:
            ctx.console.print(f"[red]Unknown /memory action:[/red] {action}")
            self._print_help(ctx)
            return False
        return handler(args, state, ctx)

    def _print_help(self, ctx: CommandContext) -> None:
        ctx.console.print(
            "\n".join(
                [
                    "[bold]Usage:[/bold] /memory <action> [args]",
                    "  /memory list [--category <cat>] [--status <status>] [--sort <field>] [--limit <n>]",  # noqa: E501
                    "  /memory search <query> [--top-k <n>] [--category <cat>] [--status <status>]",
                    "  /memory show <memory_id>",
                    "  /memory add <content> --category <cat> [--importance <0..1>] [--pin] [--status <status>] [--yes]",  # noqa: E501
                    "  /memory edit <memory_id> [--content <text>] [--category <cat>] [--status <status>] [--importance <0..1>] [--yes]",  # noqa: E501
                    "  /memory merge <memory_a_id> <memory_b_id> [--yes]",
                    "  /memory delete <memory_id> [--yes]",
                    "  /memory pin <memory_id> [--yes]",
                    "  /memory unpin <memory_id> [--yes]",
                    "  /memory approve <memory_id> [--yes]",
                    "  /memory stats",
                    "  /memory maintenance [--dry-run] [--lookback-days <n>] [--min-repeats <n>] [--older-than-days <n>] [--yes]",  # noqa: E501
                    "  /memory consolidate [--session-id <id>] [--yes]",
                    "  /memory synthesize [--lookback-days <n>] [--min-repeats <n>] [--dry-run] [--yes]",  # noqa: E501
                    "  /memory decay [--older-than-days <n>] [--dry-run] [--yes]",
                    "  /memory dedup [--dry-run] [--yes]",
                    "  /memory working [--session-id <id>]",
                    "  /memory episodes [--session-id <id>] [--since <iso>] [--until <iso>] [--limit <n>]",  # noqa: E501
                    "  /memory events --episode-id <id> [--limit <n>]",
                    "  /memory context <query> [--session-id <id>] [--top-k <n>] [--debug] [--json]",  # noqa: E501
                    "  /memory export [--file <path>] [--format json|markdown] [--category <cat>] [--status <status>] [--include-working] [--include-episodes]",  # noqa: E501
                    "  /memory import <file> [--dry-run] [--yes]",
                ]
            )
        )

    def _list(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        specs = [
            FlagSpec("--category", True, str, None),
            FlagSpec("--status", True, str, None),
            FlagSpec("--sort", True, str, "importance"),
            FlagSpec("--limit", True, int, 50),
        ]
        try:
            flags, positional = parse_flags(args, specs)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if positional:
            ctx.console.print(
                "[red]Usage:[/red] /memory list [--category <cat>] [--status <status>] [--sort <field>] [--limit <n>]"  # noqa: E501
            )
            return False

        store, _, _, _ = _build_components(ctx)
        rows = store.ltm_list(
            category=flags["--category"],
            status=flags["--status"],
            sort=flags["--sort"],
            limit=max(1, int(flags["--limit"])),
        )
        if not rows:
            ctx.console.print("[dim]No memories found.[/dim]")
            return False

        table = Table(title="Long-Term Memories")
        table.add_column("ID", style="cyan")
        table.add_column("Status", style="magenta")
        table.add_column("Category", style="green")
        table.add_column("Importance", style="yellow")
        table.add_column("Pinned", style="white")
        table.add_column("Content", style="white")
        for row in rows:
            content = row.content if len(row.content) < 90 else row.content[:87] + "..."
            table.add_row(
                row.memory_id,
                row.status,
                row.category,
                f"{row.importance:.2f}",
                "yes" if row.pinned else "no",
                content,
            )
        ctx.console.print(table)
        return False

    def _search(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        specs = [
            FlagSpec("--top-k", True, int, 12),
            FlagSpec("--category", True, str, None),
            FlagSpec("--status", True, str, None),
        ]
        try:
            flags, positional = parse_flags(args, specs)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        query = " ".join(positional).strip()
        if not query:
            ctx.console.print(
                "[red]Usage:[/red] /memory search <query> [--top-k <n>] [--category <cat>] [--status <status>]"  # noqa: E501
            )
            return False

        _, retriever, _, _ = _build_components(ctx)
        top_k = max(1, int(flags["--top-k"]))
        category = flags["--category"]
        status = flags["--status"]
        if status:
            rows = retriever.search(query, top_k=top_k, category=category, status=status)
        else:
            by_id: dict[str, Any] = {}
            for status_name in ("active", "pending", "deprecated"):
                for row in retriever.search(
                    query, top_k=top_k, category=category, status=status_name
                ):
                    existing = by_id.get(row.memory_id)
                    if existing is None or row.score > existing.score:
                        by_id[row.memory_id] = row
            rows = sorted(by_id.values(), key=lambda item: item.score, reverse=True)[:top_k]

        if not rows:
            ctx.console.print("[dim]No matching memories.[/dim]")
            return False

        table = Table(title="Memory Search")
        table.add_column("Memory", style="cyan")
        table.add_column("Score", style="yellow")
        table.add_column("Source", style="magenta")
        table.add_column("Category", style="green")
        table.add_column("Status", style="white")
        table.add_column("Content", style="white")
        for row in rows:
            content = row.content if len(row.content) < 100 else row.content[:97] + "..."
            table.add_row(
                row.memory_id,
                f"{row.score:.3f}",
                row.source,
                row.category,
                row.status,
                content,
            )
        ctx.console.print(table)
        return False

    def _show(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        if len(args) != 1:
            ctx.console.print("[red]Usage:[/red] /memory show <memory_id>")
            return False
        memory_id = args[0]
        store, _, _, _ = _build_components(ctx)
        row = store.ltm_get(memory_id)
        if row is None:
            ctx.console.print(f"[red]Memory not found:[/red] {memory_id}")
            return False
        links = store.link_list(from_id=memory_id) + store.link_list(to_id=memory_id)
        ctx.console.print(
            json.dumps(
                {
                    "memory": row.to_dict(),
                    "links": [link.to_dict() for link in links],
                },
                indent=2,
            )
        )
        return False

    def _add(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        specs = [
            FlagSpec("--category", True, str, None),
            FlagSpec("--importance", True, float, 0.5),
            FlagSpec("--status", True, str, None),
            FlagSpec("--source-type", True, str, "user_stated"),
            FlagSpec("--confidence", True, float, 0.9),
        ]
        try:
            flags, positional = parse_flags(args, specs, boolean_flags={"--pin", "--yes"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        content = " ".join(positional).strip()
        category = flags["--category"]
        if not content or not category:
            ctx.console.print(
                "[red]Usage:[/red] /memory add <content> --category <cat> "
                "[--importance <0..1>] [--pin] [--status <status>] [--yes]"
            )
            return False

        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/memory add",
            force_yes=bool(flags.get("--yes")),
        ):
            return False

        store, _, _, policy = _build_components(ctx)
        resolved_status = flags["--status"] or policy.new_memory_status(
            str(category),
            source_type=str(flags["--source-type"]),
            confidence=float(flags["--confidence"]),
        )
        row = store.ltm_add(
            LongTermMemory(
                memory_id="",
                status=str(resolved_status),
                category=str(category),
                content=content,
                content_hash=content_hash(content),
                importance=max(0.0, min(1.0, float(flags["--importance"]))),
                pinned=bool(flags.get("--pin")),
                source_type=str(flags["--source-type"]),
                metadata={"confidence": float(flags["--confidence"]), "created_by": "chat_slash"},
            ),
            dedup=True,
        )
        ctx.console.print(f"[green]Added memory:[/green] {row.memory_id} ({row.status})")
        return False

    def _edit(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        specs = [
            FlagSpec("--content", True, str, None),
            FlagSpec("--category", True, str, None),
            FlagSpec("--status", True, str, None),
            FlagSpec("--importance", True, float, None),
        ]
        try:
            flags, positional = parse_flags(args, specs, boolean_flags={"--yes"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if not positional:
            ctx.console.print(
                "[red]Usage:[/red] /memory edit <memory_id> [--content <text>] [--category <cat>] "
                "[--status <status>] [--importance <0..1>] [--yes]"
            )
            return False
        memory_id = positional[0]
        patch: dict[str, Any] = {}
        if flags["--content"] is not None:
            patch["content"] = str(flags["--content"])
        if flags["--category"] is not None:
            patch["category"] = str(flags["--category"])
        if flags["--status"] is not None:
            patch["status"] = str(flags["--status"])
        if flags["--importance"] is not None:
            patch["importance"] = max(0.0, min(1.0, float(flags["--importance"])))
        if not patch:
            ctx.console.print("[yellow]No patch fields provided.[/yellow]")
            return False

        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/memory edit",
            force_yes=bool(flags.get("--yes")),
        ):
            return False

        store, _, _, _ = _build_components(ctx)
        try:
            updated = store.ltm_edit(memory_id, **patch)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        ctx.console.print(f"[green]Updated memory:[/green] {updated.memory_id}")
        return False

    def _merge(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        try:
            flags, positional = parse_flags(args, [], boolean_flags={"--yes"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if len(positional) != 2:
            ctx.console.print("[red]Usage:[/red] /memory merge <memory_a_id> <memory_b_id> [--yes]")
            return False
        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/memory merge",
            force_yes=bool(flags.get("--yes")),
        ):
            return False

        _, _, consolidator, _ = _build_components(ctx)
        try:
            canonical = consolidator.ltm_merge(positional[0], positional[1])
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        superseded = positional[1] if canonical.memory_id == positional[0] else positional[0]
        ctx.console.print(
            f"[green]Merged memories:[/green] canonical={canonical.memory_id} superseded={superseded}"  # noqa: E501
        )
        return False

    def _delete(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        try:
            flags, positional = parse_flags(args, [], boolean_flags={"--yes"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if len(positional) != 1:
            ctx.console.print("[red]Usage:[/red] /memory delete <memory_id> [--yes]")
            return False
        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/memory delete",
            force_yes=bool(flags.get("--yes")),
        ):
            return False

        store, _, _, _ = _build_components(ctx)
        try:
            store.ltm_delete(positional[0])
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        ctx.console.print(f"[green]Deleted memory:[/green] {positional[0]}")
        return False

    def _pin(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        try:
            flags, positional = parse_flags(args, [], boolean_flags={"--yes"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if len(positional) != 1:
            ctx.console.print("[red]Usage:[/red] /memory pin <memory_id> [--yes]")
            return False
        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/memory pin",
            force_yes=bool(flags.get("--yes")),
        ):
            return False
        store, _, _, _ = _build_components(ctx)
        try:
            row = store.ltm_pin(positional[0], True)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        ctx.console.print(f"[green]Pinned:[/green] {row.memory_id}")
        return False

    def _unpin(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        try:
            flags, positional = parse_flags(args, [], boolean_flags={"--yes"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if len(positional) != 1:
            ctx.console.print("[red]Usage:[/red] /memory unpin <memory_id> [--yes]")
            return False
        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/memory unpin",
            force_yes=bool(flags.get("--yes")),
        ):
            return False
        store, _, _, _ = _build_components(ctx)
        try:
            row = store.ltm_pin(positional[0], False)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        ctx.console.print(f"[green]Unpinned:[/green] {row.memory_id}")
        return False

    def _approve(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        try:
            flags, positional = parse_flags(args, [], boolean_flags={"--yes"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if len(positional) != 1:
            ctx.console.print("[red]Usage:[/red] /memory approve <memory_id> [--yes]")
            return False
        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/memory approve",
            force_yes=bool(flags.get("--yes")),
        ):
            return False
        store, _, _, _ = _build_components(ctx)
        try:
            row = store.ltm_approve(positional[0])
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        ctx.console.print(f"[green]Approved memory:[/green] {row.memory_id}")
        return False

    def _stats(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = (args, state)
        store, _, _, _ = _build_components(ctx)
        ctx.print_json(store.stats())
        return False

    def _maintenance(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        specs = [
            FlagSpec("--lookback-days", True, int, 30),
            FlagSpec("--min-repeats", True, int, 3),
            FlagSpec("--older-than-days", True, int, 90),
        ]
        try:
            flags, positional = parse_flags(args, specs, boolean_flags={"--dry-run", "--yes"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if positional:
            ctx.console.print(
                "[red]Usage:[/red] /memory maintenance [--dry-run] [--lookback-days <n>] "
                "[--min-repeats <n>] [--older-than-days <n>] [--yes]"
            )
            return False

        dry_run = bool(flags.get("--dry-run"))
        if (not dry_run) and not confirm_mutating_command(
            state,
            ctx,
            command_name="/memory maintenance",
            force_yes=bool(flags.get("--yes")),
        ):
            return False

        _, _, consolidator, _ = _build_components(ctx)
        synthesis = consolidator.synthesize_long_term(
            lookback_days=max(1, int(flags["--lookback-days"])),
            min_repeats=max(1, int(flags["--min-repeats"])),
            dry_run=dry_run,
        )
        dedup = consolidator.dedup_merge_similar(dry_run=dry_run)
        decay = consolidator.run_decay(
            older_than_days=max(1, int(flags["--older-than-days"])),
            dry_run=dry_run,
        )
        ctx.console.print(
            f"[green]Maintenance complete:[/green] dry_run={str(dry_run).lower()} "
            f"synthesis(created={len(synthesis.created_ids)}, proposed={len(synthesis.proposed)}) "
            f"dedup(merged={len(dedup.merges)}) "
            f"decay(adjusted={len(decay.decayed)}, pruned={len(decay.pruned)})"
        )
        if dry_run:
            ctx.console.print("[bold]Dry-run diff[/bold]")
            for candidate in synthesis.proposed[:20]:
                ctx.console.print(f"+ [{candidate.category}] {candidate.content}")
            for row in dedup.merges[:20]:
                ctx.console.print(
                    f"≈ merge {row['canonical_id']} <- {row['deprecated_id']} (sim={row['similarity']})"  # noqa: E501
                )
            for row in decay.decayed[:20]:
                ctx.console.print(
                    f"~ {row['memory_id']} importance {row['old_importance']:.2f} -> {row['new_importance']:.2f}"  # noqa: E501
                )
            for memory_id in decay.pruned[:20]:
                ctx.console.print(f"- {memory_id} (would deprecate)")
        return False

    def _consolidate(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        specs = [FlagSpec("--session-id", True, str, None)]
        try:
            flags, positional = parse_flags(args, specs, boolean_flags={"--yes"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if positional:
            ctx.console.print("[red]Usage:[/red] /memory consolidate [--session-id <id>] [--yes]")
            return False
        session_id = str(flags["--session-id"] or state.session_id)
        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/memory consolidate",
            force_yes=bool(flags.get("--yes")),
        ):
            return False
        _, _, consolidator, _ = _build_components(ctx)
        episode = consolidator.consolidate_session(session_id)
        ctx.console.print(
            f"[green]Consolidated session:[/green] {session_id} -> {episode.episode_id}"
        )
        return False

    def _synthesize(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        specs = [
            FlagSpec("--lookback-days", True, int, 30),
            FlagSpec("--min-repeats", True, int, 3),
        ]
        try:
            flags, positional = parse_flags(args, specs, boolean_flags={"--dry-run", "--yes"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if positional:
            ctx.console.print(
                "[red]Usage:[/red] /memory synthesize [--lookback-days <n>] [--min-repeats <n>] [--dry-run] [--yes]"  # noqa: E501
            )
            return False
        dry_run = bool(flags.get("--dry-run"))
        if (not dry_run) and not confirm_mutating_command(
            state,
            ctx,
            command_name="/memory synthesize",
            force_yes=bool(flags.get("--yes")),
        ):
            return False
        _, _, consolidator, _ = _build_components(ctx)
        report = consolidator.synthesize_long_term(
            lookback_days=max(1, int(flags["--lookback-days"])),
            min_repeats=max(1, int(flags["--min-repeats"])),
            dry_run=dry_run,
        )
        ctx.console.print(
            f"[green]Synthesis complete:[/green] proposed={len(report.proposed)} "
            f"created={len(report.created_ids)} dedup_hits={report.dedup_hits}"
        )
        return False

    def _decay(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        specs = [FlagSpec("--older-than-days", True, int, 90)]
        try:
            flags, positional = parse_flags(args, specs, boolean_flags={"--dry-run", "--yes"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if positional:
            ctx.console.print(
                "[red]Usage:[/red] /memory decay [--older-than-days <n>] [--dry-run] [--yes]"
            )
            return False
        dry_run = bool(flags.get("--dry-run"))
        if (not dry_run) and not confirm_mutating_command(
            state,
            ctx,
            command_name="/memory decay",
            force_yes=bool(flags.get("--yes")),
        ):
            return False
        _, _, consolidator, _ = _build_components(ctx)
        report = consolidator.run_decay(
            older_than_days=max(1, int(flags["--older-than-days"])),
            dry_run=dry_run,
        )
        ctx.console.print(
            f"[green]Decay complete:[/green] adjusted={len(report.decayed)} pruned={len(report.pruned)}"  # noqa: E501
        )
        return False

    def _dedup(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        try:
            flags, positional = parse_flags(args, [], boolean_flags={"--dry-run", "--yes"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if positional:
            ctx.console.print("[red]Usage:[/red] /memory dedup [--dry-run] [--yes]")
            return False
        dry_run = bool(flags.get("--dry-run"))
        if (not dry_run) and not confirm_mutating_command(
            state,
            ctx,
            command_name="/memory dedup",
            force_yes=bool(flags.get("--yes")),
        ):
            return False
        _, _, consolidator, _ = _build_components(ctx)
        report = consolidator.dedup_merge_similar(dry_run=dry_run)
        prefix = "Dedup preview" if dry_run else "Dedup complete"
        ctx.console.print(
            f"[green]{prefix}:[/green] merged={len(report.merges)} "
            f"evaluated_pairs={report.evaluated_pairs} threshold={report.threshold:.2f}"
        )
        return False

    def _working(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        specs = [FlagSpec("--session-id", True, str, None)]
        try:
            flags, positional = parse_flags(args, specs)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if positional:
            ctx.console.print("[red]Usage:[/red] /memory working [--session-id <id>]")
            return False
        session_id = str(flags["--session-id"] or state.session_id)
        store, _, _, _ = _build_components(ctx)
        rows = store.wm_list(session_id)
        if not rows:
            ctx.console.print("[dim]No working memory rows.[/dim]")
            return False
        table = Table(title=f"Working Memory ({session_id})")
        table.add_column("Type", style="cyan")
        table.add_column("Key", style="magenta")
        table.add_column("Confidence", style="yellow")
        table.add_column("Content", style="white")
        for row in rows:
            content = row.content if len(row.content) < 100 else row.content[:97] + "..."
            table.add_row(row.memory_type, row.key, f"{row.confidence:.2f}", content)
        ctx.console.print(table)
        return False

    def _episodes(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        specs = [
            FlagSpec("--session-id", True, str, None),
            FlagSpec("--since", True, str, None),
            FlagSpec("--until", True, str, None),
            FlagSpec("--limit", True, int, 100),
        ]
        try:
            flags, positional = parse_flags(args, specs)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if positional:
            ctx.console.print(
                "[red]Usage:[/red] /memory episodes [--session-id <id>] [--since <iso>] [--until <iso>] [--limit <n>]"  # noqa: E501
            )
            return False
        store, _, _, _ = _build_components(ctx)
        rows = store.ep_list(
            session_id=flags["--session-id"],
            since=flags["--since"],
            until=flags["--until"],
            limit=max(1, int(flags["--limit"])),
        )
        if not rows:
            ctx.console.print("[dim]No episodes found.[/dim]")
            return False
        table = Table(title="Episodes")
        table.add_column("Episode", style="cyan")
        table.add_column("Type", style="magenta")
        table.add_column("Session", style="white")
        table.add_column("Started", style="yellow")
        table.add_column("Ended", style="green")
        for row in rows:
            table.add_row(
                row.episode_id,
                row.episode_type,
                row.session_id or "",
                row.started_at or "",
                row.ended_at or "",
            )
        ctx.console.print(table)
        return False

    def _events(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        specs = [
            FlagSpec("--episode-id", True, str, None),
            FlagSpec("--limit", True, int, 500),
        ]
        try:
            flags, positional = parse_flags(args, specs)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if positional or not flags["--episode-id"]:
            ctx.console.print("[red]Usage:[/red] /memory events --episode-id <id> [--limit <n>]")
            return False
        episode_id = str(flags["--episode-id"])
        store, _, _, _ = _build_components(ctx)
        rows = store.ee_list(episode_id=episode_id, limit=max(1, int(flags["--limit"])))
        if not rows:
            ctx.console.print("[dim]No episodic events found.[/dim]")
            return False
        # Bump access counters — see brain/cli/memory.py memory_events for rationale.
        store.ee_touch_access([row.event_id for row in rows])
        table = Table(title=f"Episodic Events ({episode_id})")
        table.add_column("Seq", style="cyan")
        table.add_column("Type", style="magenta")
        table.add_column("Actor", style="green")
        table.add_column("Timestamp", style="yellow")
        table.add_column("Summary", style="white")
        for row in rows:
            summary = row.summary if len(row.summary) < 100 else row.summary[:97] + "..."
            table.add_row(
                str(row.seq_no),
                row.event_type,
                row.actor,
                row.ts,
                summary,
            )
        ctx.console.print(table)
        return False

    def _context(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        specs = [
            FlagSpec("--session-id", True, str, None),
            FlagSpec("--top-k", True, int, 12),
        ]
        try:
            flags, positional = parse_flags(args, specs, boolean_flags={"--debug", "--json"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        query = " ".join(positional).strip()
        if not query:
            ctx.console.print(
                "[red]Usage:[/red] /memory context <query> [--session-id <id>] [--top-k <n>] [--debug] [--json]"  # noqa: E501
            )
            return False
        session_id = str(flags["--session-id"] or state.session_id)
        _, retriever, _, _ = _build_components(ctx)
        context = retriever.retrieve_for_context(
            query,
            session_id=session_id,
            top_k=max(1, int(flags["--top-k"])),
        )
        if bool(flags.get("--json")):
            ctx.print_json(
                {
                    "session_id": session_id,
                    "query": query,
                    "context": context.to_dict(),
                }
            )
            return False
        if context.formatted_text:
            ctx.console.print(context.formatted_text)
        else:
            ctx.console.print("[dim]No memory context available for query.[/dim]")
        if bool(flags.get("--debug")):
            ctx.print_json(context.debug)
        return False

    def _export(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        specs = [
            FlagSpec("--file", True, str, None),
            FlagSpec("--format", True, str, "json"),
            FlagSpec("--category", True, str, None),
            FlagSpec("--status", True, str, None),
            FlagSpec("--limit", True, int, 50000),
        ]
        try:
            flags, positional = parse_flags(
                args,
                specs,
                boolean_flags={"--include-working", "--include-episodes"},
            )
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if positional:
            ctx.console.print(
                "[red]Usage:[/red] /memory export [--file <path>] [--format json|markdown] "
                "[--category <cat>] [--status <status>] [--include-working] [--include-episodes]"
            )
            return False

        fmt = str(flags["--format"]).strip().lower()
        if fmt not in {"json", "markdown"}:
            ctx.console.print(f"[red]Unsupported export format:[/red] {flags['--format']}")
            return False

        store, _, _, _ = _build_components(ctx)
        payload = _build_export_payload(
            store,
            category=flags["--category"],
            status=flags["--status"],
            include_working=bool(flags.get("--include-working")),
            include_episodes=bool(flags.get("--include-episodes")),
            limit=max(1, int(flags["--limit"])),
        )
        serialized = (
            json.dumps(payload, indent=2) if fmt == "json" else _render_export_markdown(payload)
        )

        out_file = flags["--file"]
        if out_file:
            destination = Path(str(out_file)).expanduser().resolve()
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(serialized, encoding="utf-8")
            ctx.console.print(f"[green]Exported memory snapshot:[/green] {destination}")
            return False

        ctx.console.print(serialized)
        return False

    def _import(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        try:
            flags, positional = parse_flags(args, [], boolean_flags={"--dry-run", "--yes"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if len(positional) != 1:
            ctx.console.print("[red]Usage:[/red] /memory import <file> [--dry-run] [--yes]")
            return False
        source = Path(positional[0]).expanduser()
        if not source.exists():
            ctx.console.print(f"[red]File not found:[/red] {source}")
            return False

        dry_run = bool(flags.get("--dry-run"))
        if (not dry_run) and not confirm_mutating_command(
            state,
            ctx,
            command_name="/memory import",
            force_yes=bool(flags.get("--yes")),
        ):
            return False

        try:
            payload = json.loads(source.read_text(encoding="utf-8"))
        except Exception as exc:
            ctx.console.print(f"[red]Failed to parse import file:[/red] {exc}")
            return False
        if not isinstance(payload, dict):
            ctx.console.print("[red]Import payload must be a JSON object.[/red]")
            return False

        ltm_rows = [_as_dict(row) for row in _as_list(payload.get("long_term_memories"))]
        link_rows = [_as_dict(row) for row in _as_list(payload.get("memory_links"))]
        episode_rows = [_as_dict(row) for row in _as_list(payload.get("episodes"))]
        event_rows = [_as_dict(row) for row in _as_list(payload.get("episodic_events"))]
        working_rows = [_as_dict(row) for row in _as_list(payload.get("working_memory"))]

        store, _, _, _ = _build_components(ctx)

        ltm_created = 0
        ltm_updated = 0
        ltm_unchanged = 0
        dedup_redirects = 0
        links_applied = 0
        links_skipped = 0
        episodes_upserted = 0
        events_created = 0
        events_skipped = 0
        working_upserted = 0
        id_map: dict[str, str] = {}

        for raw in ltm_rows:
            content = str(raw.get("content", "")).strip()
            if not content:
                continue
            imported = LongTermMemory(
                memory_id=str(raw.get("memory_id", "") or ""),
                status=str(raw.get("status", "pending")),
                category=str(raw.get("category", "fact")),
                content=content,
                content_hash=str(raw.get("content_hash", "") or content_hash(content)),
                importance=float(raw.get("importance", 0.5)),
                access_count=int(raw.get("access_count", 0)),
                pinned=_as_bool(raw.get("pinned", False)),
                source_type=str(raw.get("source_type", "system_derived")),
                source_episode_ids=[
                    str(v) for v in _as_list(raw.get("source_episode_ids")) if v is not None
                ],
                entities=[str(v) for v in _as_list(raw.get("entities")) if v is not None],
                metadata=_as_dict(raw.get("metadata")),
                created_at=str(raw["created_at"]) if raw.get("created_at") is not None else None,
                updated_at=str(raw["updated_at"]) if raw.get("updated_at") is not None else None,
                last_accessed_at=str(raw["last_accessed_at"])
                if raw.get("last_accessed_at") is not None
                else None,
            )

            imported_id = imported.memory_id
            existing = store.ltm_get(imported_id) if imported_id else None
            if existing is not None:
                patch: dict[str, Any] = {}
                if existing.status != imported.status:
                    patch["status"] = imported.status
                if existing.category != imported.category:
                    patch["category"] = imported.category
                if existing.content != imported.content:
                    patch["content"] = imported.content
                if float(existing.importance) != float(imported.importance):
                    patch["importance"] = float(imported.importance)
                if int(existing.access_count) != int(imported.access_count):
                    patch["access_count"] = int(imported.access_count)
                if bool(existing.pinned) != bool(imported.pinned):
                    patch["pinned"] = bool(imported.pinned)
                if existing.source_type != imported.source_type:
                    patch["source_type"] = imported.source_type
                if list(existing.source_episode_ids) != list(imported.source_episode_ids):
                    patch["source_episode_ids"] = list(imported.source_episode_ids)
                if list(existing.entities) != list(imported.entities):
                    patch["entities"] = list(imported.entities)
                if dict(existing.metadata) != dict(imported.metadata):
                    patch["metadata"] = dict(imported.metadata)
                if existing.last_accessed_at != imported.last_accessed_at:
                    patch["last_accessed_at"] = imported.last_accessed_at

                if patch:
                    ltm_updated += 1
                    if not dry_run:
                        store.ltm_edit(imported_id, **patch)
                else:
                    ltm_unchanged += 1
                id_map[imported_id] = imported_id
                continue

            ltm_created += 1
            if dry_run:
                if imported_id:
                    id_map[imported_id] = imported_id
                continue
            stored = store.ltm_add(imported, dedup=True)
            if imported_id:
                id_map[imported_id] = stored.memory_id
                if imported_id != stored.memory_id:
                    dedup_redirects += 1

        for raw in episode_rows:
            episode_id = str(raw.get("episode_id", "")).strip()
            episode_type = str(raw.get("episode_type", "")).strip()
            if not episode_id or not episode_type:
                continue
            episodes_upserted += 1
            if not dry_run:
                store.ep_create(
                    Episode(
                        episode_id=episode_id,
                        episode_type=episode_type,
                        session_id=str(raw["session_id"])
                        if raw.get("session_id") is not None
                        else None,
                        trace_id=str(raw["trace_id"]) if raw.get("trace_id") is not None else None,
                        title=str(raw["title"]) if raw.get("title") is not None else None,
                        summary=str(raw["summary"]) if raw.get("summary") is not None else None,
                        started_at=str(raw["started_at"])
                        if raw.get("started_at") is not None
                        else None,
                        ended_at=str(raw["ended_at"]) if raw.get("ended_at") is not None else None,
                        metadata=_as_dict(raw.get("metadata")),
                        created_at=str(raw["created_at"])
                        if raw.get("created_at") is not None
                        else None,
                        updated_at=str(raw["updated_at"])
                        if raw.get("updated_at") is not None
                        else None,
                    )
                )

        for raw in event_rows:
            episode_id = str(raw.get("episode_id", "")).strip()
            event_type = str(raw.get("event_type", "")).strip()
            actor = str(raw.get("actor", "")).strip()
            summary = str(raw.get("summary", "")).strip()
            if not episode_id or not event_type or not actor or not summary:
                continue
            event_id = str(raw.get("event_id", "") or "")
            if event_id and store.ee_get(event_id) is not None:
                events_skipped += 1
                continue
            events_created += 1
            if not dry_run:
                store.ee_append(
                    EpisodicEvent(
                        event_id=event_id,
                        episode_id=episode_id,
                        ts=str(raw.get("ts") or _utc_now()),
                        seq_no=max(0, int(raw.get("seq_no", 0))),
                        event_type=event_type,
                        actor=actor,
                        summary=summary,
                        detail=_as_dict(raw.get("detail")),
                        entities=[str(v) for v in _as_list(raw.get("entities")) if v is not None],
                        session_id=str(raw["session_id"])
                        if raw.get("session_id") is not None
                        else None,
                        trace_id=str(raw["trace_id"]) if raw.get("trace_id") is not None else None,
                        created_at=str(raw["created_at"])
                        if raw.get("created_at") is not None
                        else None,
                        updated_at=str(raw["updated_at"])
                        if raw.get("updated_at") is not None
                        else None,
                    )
                )

        for raw in working_rows:
            session_id = str(raw.get("session_id", "")).strip()
            memory_type = str(raw.get("memory_type", "")).strip()
            key = str(raw.get("key", "")).strip()
            content = str(raw.get("content", "")).strip()
            if not session_id or not memory_type or not key or not content:
                continue
            working_upserted += 1
            if not dry_run:
                store.wm_upsert(
                    WorkingMemoryItem(
                        session_id=session_id,
                        memory_type=memory_type,
                        key=key,
                        content=content,
                        confidence=float(raw.get("confidence", 0.5)),
                        metadata=_as_dict(raw.get("metadata")),
                        turn_id=str(raw["turn_id"]) if raw.get("turn_id") is not None else None,
                        created_at=str(raw["created_at"])
                        if raw.get("created_at") is not None
                        else None,
                        updated_at=str(raw["updated_at"])
                        if raw.get("updated_at") is not None
                        else None,
                        expires_at=str(raw["expires_at"])
                        if raw.get("expires_at") is not None
                        else None,
                    )
                )

        existing_link_keys = {(row.from_id, row.to_id, row.link_type) for row in store.link_list()}
        for raw in link_rows:
            from_id = str(raw.get("from_id", "")).strip()
            to_id = str(raw.get("to_id", "")).strip()
            link_type = str(raw.get("link_type", "")).strip()
            if not from_id or not to_id or not link_type:
                links_skipped += 1
                continue
            mapped_from = id_map.get(from_id, from_id)
            mapped_to = id_map.get(to_id, to_id)
            key = (mapped_from, mapped_to, link_type)
            if key in existing_link_keys:
                links_skipped += 1
                continue
            links_applied += 1
            existing_link_keys.add(key)
            if not dry_run:
                store.link_add(
                    MemoryLink(
                        link_id="",
                        from_id=mapped_from,
                        to_id=mapped_to,
                        link_type=link_type,
                        metadata=_as_dict(raw.get("metadata")),
                    )
                )

        ctx.console.print(
            "[green]Import complete:[/green] "
            f"dry_run={str(dry_run).lower()} "
            f"ltm(created={ltm_created}, updated={ltm_updated}, unchanged={ltm_unchanged}, redirects={dedup_redirects}) "  # noqa: E501
            f"episodes(upserted={episodes_upserted}) "
            f"events(created={events_created}, skipped={events_skipped}) "
            f"working(upserted={working_upserted}) "
            f"links(applied={links_applied}, skipped={links_skipped})"
        )
        return False
