"""``sb doctor`` — environment health-check command."""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

import typer

from brain.cli._factory import console
from brain.contracts.paths import snapshot_schema_path
from brain.runtime.readiness import (
    collect_cli_readiness,
    default_synthesis_provider_status,
    ensure_vault_scaffold,
)


def _same_path(left: Path, right: Path) -> bool:
    try:
        return left.expanduser().resolve() == right.expanduser().resolve()
    except OSError:
        return left.expanduser().absolute() == right.expanduser().absolute()


def _repo_local_env_hint(state_dir: Path) -> str | None:
    cwd = Path.cwd()
    local_config = cwd / ".secondbrain" / "config" / "config.yaml"
    local_state = cwd / ".secondbrain" / "state"
    if not local_config.exists() or _same_path(state_dir, local_state):
        return None

    local_vault = cwd / "demo_vault"
    if not local_vault.exists():
        local_vault = cwd / "vault"
    return (
        "For this checkout: "
        f"SB_CONFIG={local_config} "
        f"SB_STATE_DIR={local_state} "
        f"SB_VAULT_DIR={local_vault} "
        "sb doctor"
    )


def _state_dir_fix_hint(state_dir: Path) -> str:
    base = "Set SB_STATE_DIR to a writable path or update paths.state_dir in config"
    repo_hint = _repo_local_env_hint(state_dir)
    if repo_hint:
        return f"{base}. {repo_hint}"
    return base


def _unique(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if not item or item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def _run_doctor(*, verbose: bool = False, fix: bool = False) -> None:
    all_ok = True
    ok_count = 0
    warn_count = 0
    fail_count = 0
    failure_hints: list[str] = []

    def ok(label: str, detail: str = "") -> None:
        nonlocal ok_count
        ok_count += 1
        msg = f"[green][OK][/green]   {label}"
        if detail:
            msg += f"  [dim]{detail}[/dim]"
        console.print(msg)

    def warn(label: str, fix_hint: str = "") -> None:
        nonlocal warn_count
        warn_count += 1
        console.print(f"[yellow][WARN][/yellow] {label}")
        if fix_hint:
            console.print(f"         [dim]{fix_hint}[/dim]")

    def fail(label: str, fix_hint: str = "") -> None:
        nonlocal all_ok, fail_count
        all_ok = False
        fail_count += 1
        console.print(f"[red][FAIL][/red] {label}")
        if fix_hint:
            failure_hints.append(fix_hint)
            console.print(f"         [dim]{fix_hint}[/dim]")

    def section(title: str) -> None:
        console.print(f"\n[bold]{title}[/bold]")

    console.print("[bold]SecondBrain Doctor[/bold]\n")
    readiness = collect_cli_readiness()

    if fix:
        console.print("[bold]Applying safe local fixes[/bold]")
        from brain.cli.config_cmd import write_starter_config
        from brain.config import get_settings, reset_settings

        if readiness.config_present:
            console.print(f"[dim]Config file already present:[/dim] {readiness.config_path}")
        else:
            write_starter_config(readiness.config_path, overwrite=False)
            console.print(f"[green][FIX][/green] Created starter config at {readiness.config_path}")

        created_paths = ensure_vault_scaffold(readiness.vault_path)
        if created_paths:
            console.print(f"[green][FIX][/green] Ensured vault scaffold at {readiness.vault_path}")
            for created in created_paths:
                if created != readiness.vault_path:
                    console.print(f"         [dim]created {created}[/dim]")
        else:
            console.print(f"[dim]Vault scaffold already present:[/dim] {readiness.vault_path}")

        state_dir = get_settings().paths.state_dir
        try:
            state_dir.mkdir(parents=True, exist_ok=True)
            if os.access(state_dir, os.W_OK):
                console.print(f"[green][FIX][/green] Ensured state dir at {state_dir}")
            else:
                console.print(f"[yellow][WARN][/yellow] State dir is not writable: {state_dir}")
                console.print(f"         [dim]{_state_dir_fix_hint(state_dir)}[/dim]")
        except OSError as exc:
            console.print(f"[yellow][WARN][/yellow] Could not create state dir: {state_dir}")
            console.print(f"         [dim]{exc}; {_state_dir_fix_hint(state_dir)}[/dim]")

        console.print(
            "[dim]Unresolved items still require manual action: provider API keys, ingest, and index.[/dim]\n"  # noqa: E501
        )
        reset_settings()

    section("Environment")
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    if sys.version_info >= (3, 10):
        ok("Python version", py_ver)
    else:
        fail(f"Python {py_ver} (requires >= 3.10)", "Install Python 3.10+")

    from brain.config import get_config_path, get_settings

    config_path = get_config_path()
    if config_path.exists():
        ok("Config file", str(config_path))
    else:
        warn("No config file found", f"Create one at {config_path} or run sb config init")

    section("Workspace")
    settings = get_settings()
    vault = settings.paths.vault
    state_dir = settings.paths.state_dir
    state_dir_can_write = False
    if vault.exists():
        file_count = sum(1 for f in vault.rglob("*") if f.is_file() and not f.name.startswith("."))
        ok("Vault", f"{vault} ({file_count} docs)")
    else:
        warn(
            f"Vault missing: {vault}",
            "Run sb doctor --fix or mkdir -p vault/ and add your markdown files",
        )
    if state_dir.exists():
        if os.access(state_dir, os.W_OK):
            state_dir_can_write = True
            ok("State dir", str(state_dir))
        else:
            fail(
                f"State dir is not writable: {state_dir}",
                _state_dir_fix_hint(state_dir),
            )
    else:
        parent_dir = state_dir.parent
        if parent_dir.exists() and os.access(parent_dir, os.W_OK):
            state_dir_can_write = True
            warn("State dir missing", f"Will be created on first write at {state_dir}")
        else:
            fail(
                f"State dir parent is not writable: {parent_dir}",
                _state_dir_fix_hint(state_dir),
            )

    provider_name, provider_ready, provider_detail = default_synthesis_provider_status(settings)
    if provider_ready:
        ok("LLM provider", provider_detail)
    else:
        warn(
            "LLM provider not ready" if provider_name else "LLM provider not configured",
            provider_detail,
        )

    readiness = collect_cli_readiness()
    if readiness.promoted_knowledge_ready:
        ok("Promoted knowledge", f"{readiness.promoted_knowledge_count} records")
    else:
        warn(
            "Promoted knowledge not built",
            "Use sb capture ... for quick context, or run sb ingest vault/ to build promoted knowledge from an existing vault",  # noqa: E501
        )
    if readiness.context_index_ready:
        ok("Offline context index", f"{readiness.context_item_count} items")
    else:
        warn(
            "Offline context index not built",
            "Optional: run sb context index after capture or ingest if you want the offline context index",  # noqa: E501
        )
    if readiness.recent_session_count:
        ok("Recent chats", f"{readiness.recent_session_count} session(s)")
    else:
        warn("Recent chats", "No recent chat sessions yet. Start one with sb chat")

    section("Models and Indexes")
    if not state_dir_can_write:
        warn(
            "Embedding model skipped",
            "State dir is not writable; fix state storage before loading indexes",
        )
    else:
        try:
            from brain.state import VectorStore

            vs = VectorStore(
                settings.paths.chroma_dir,
                model_name=settings.retrieval.embedding_model,
                fallback_model_names=settings.retrieval.embedding_fallback_models,
            )
            model_name = getattr(vs, "_model_name", settings.retrieval.embedding_model)
            ok("Embedding model", model_name)
        except Exception as exc:
            detail = str(exc)
            if (
                "readonly database" in detail.lower()
                or "unable to open database file" in detail.lower()
            ):
                warn(
                    f"Embedding model: {detail}",
                    _state_dir_fix_hint(state_dir),
                )
            else:
                warn(f"Embedding model: {detail}", "pip install sentence-transformers")

    try:
        chroma_dir = settings.paths.chroma_dir
        if chroma_dir.exists():
            ok("ChromaDB directory", str(chroma_dir))
        else:
            warn("ChromaDB directory missing", "Will be created on first sb ingest")
    except Exception as exc:
        warn(f"ChromaDB check: {exc}")

    section("State and Integrity")
    if not state_dir_can_write:
        warn("SQLite state DB", "Skipped until the state dir is writable")
    else:
        try:
            from brain.state import run_migrations, split_check

            applied = run_migrations(settings.paths.db_path)
            split_status = split_check(settings.paths.state_dir)
            runtime_db = settings.paths.runtime_db_path
            db_size_mb = runtime_db.stat().st_size / (1024 * 1024) if runtime_db.exists() else 0.0
            ok("Runtime DB", f"{runtime_db} ({db_size_mb:.2f} MB)")
            ok("SQLite state DB", str(runtime_db))
            for label, db_path in (
                ("Memory DB", settings.paths.memory_db_path),
                ("Knowledge DB", settings.paths.knowledge_db_path),
                ("Work DB", settings.paths.work_db_path),
                ("Travel DB", settings.paths.travel_db_path),
            ):
                if db_path.exists():
                    size_mb = db_path.stat().st_size / (1024 * 1024)
                    ok(label, f"{db_path} ({size_mb:.2f} MB)")
                else:
                    warn(label, f"{db_path} has not been created yet")
            if applied:
                ok("State migrations", f"applied {len(applied)} change(s) across split DBs")
            else:
                ok("State migrations", "up to date")
            if split_status.split_required:
                warn(
                    "Legacy events.db pending split",
                    "Run sb doctor split-state --apply before using normal CLI commands",
                )
            elif split_status.split_applied:
                ok("Legacy split status", "applied")

            with sqlite3.connect(str(runtime_db)) as conn:
                journal_mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0] or "")
                integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0] or "")
                if journal_mode.lower() == "wal":
                    ok("SQLite journal mode", journal_mode)
                else:
                    warn(
                        "SQLite journal mode", f"{journal_mode or 'unknown'} detected; expected WAL"
                    )
                if integrity.lower() == "ok":
                    ok("SQLite integrity", "ok")
                else:
                    fail("SQLite integrity", integrity)
                if verbose:
                    try:
                        wal_path = Path(f"{runtime_db}-wal")
                        shm_path = Path(f"{runtime_db}-shm")
                        extras: list[str] = []
                        if wal_path.exists():
                            extras.append(f"WAL={wal_path.stat().st_size / (1024 * 1024):.2f} MB")
                        if shm_path.exists():
                            extras.append(f"SHM={shm_path.stat().st_size / 1024:.0f} KB")
                        if extras:
                            ok("SQLite sidecars", ", ".join(extras))
                    except OSError:
                        pass
        except Exception as exc:
            fail(
                f"SQLite state DB: {exc}",
                _state_dir_fix_hint(settings.paths.state_dir),
            )

    try:
        ak_db = settings.paths.antahkarana_db_path
        if ak_db.exists():
            ak_size_mb = ak_db.stat().st_size / (1024 * 1024)
            ok("Antahkarana DB", f"{ak_db} ({ak_size_mb:.2f} MB)")
            with sqlite3.connect(str(ak_db)) as ak_conn:
                ak_journal = str(ak_conn.execute("PRAGMA journal_mode").fetchone()[0] or "")
                ak_integrity = str(ak_conn.execute("PRAGMA integrity_check").fetchone()[0] or "")
                ak_tables = [
                    r[0]
                    for r in ak_conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
                    ).fetchall()
                ]
            if ak_journal.lower() == "wal":
                ok("Antahkarana journal mode", "wal")
            else:
                warn(
                    "Antahkarana journal mode",
                    f"{ak_journal or 'unknown'} detected; expected WAL",
                )
            if ak_integrity.lower() == "ok":
                ok("Antahkarana integrity", "ok")
            else:
                fail("Antahkarana integrity", ak_integrity)
            ok("Antahkarana tables", f"{len(ak_tables)} tables")
        else:
            ok("Antahkarana DB", f"not yet created ({ak_db}); will be created on first use")
    except Exception as exc:
        warn(f"Antahkarana DB: {exc}")

    section("Developer Surface")
    try:
        import brain.sdk as _sdk  # noqa: F401
        from brain.sdk import SecondBrain as _SB  # noqa: F401

        ok("SDK importable", "from brain.sdk import SecondBrain")
    except Exception as exc:
        fail(f"SDK import failed: {exc}", "Run `pip install -e .` to reinstall the package")

    try:
        from brain.patterns import (  # noqa: F401
            HITLAgent,
            MultiAgentOrchestrator,
            PlanAndExecuteAgent,
            RAGAgent,
            ReActAgent,
            ReflexionAgent,
            StreamingReActAgent,
        )

        ok(
            "Patterns library",
            "7 patterns importable (ReAct, PlanExec, Reflexion, MultiAgent, RAG, Streaming, HITL)",
        )
    except Exception as exc:
        fail(f"Patterns library: {exc}", "Run `pip install -e .` to reinstall")

    try:
        from importlib.metadata import PackageNotFoundError
        from importlib.metadata import version as _pkg_version

        import brain as _brain_pkg

        try:
            pyproject_version = _pkg_version("secondbrain")
            brain_version = _brain_pkg.__version__
            if brain_version == pyproject_version:
                ok("Version consistency", f"brain.__version__ == {brain_version}")
            else:
                warn(
                    f"Version mismatch: brain.__version__={brain_version!r} vs pyproject={pyproject_version!r}",  # noqa: E501
                    "Re-install the package: pip install -e .",
                )
        except PackageNotFoundError:
            warn(
                "Package 'secondbrain' not registered with pip",
                "Run `pip install -e .` from the repo root",
            )
    except Exception as exc:
        warn(f"Version check failed: {exc}")

    schema_contract = snapshot_schema_path("v1")
    if schema_contract.is_file():
        ok("Snapshot schema contract", str(schema_contract))
    else:
        warn(
            f"Snapshot schema contract not found: {schema_contract}",
            "Run `git checkout contracts/snapshot/` or check your checkout is complete",
        )

    from brain.agent import AgentToolRegistry

    available_tool_sets = set(AgentToolRegistry.AVAILABLE_TOOL_SETS)
    for profile_name, profile in sorted(settings.agents.profiles.items()):
        unknown = sorted(set(profile.tool_sets) - available_tool_sets)
        if unknown:
            fail(
                f"Profile '{profile_name}' has unknown tool set(s): {', '.join(unknown)}",
                f"Remove or fix tool_sets in config for profile '{profile_name}'",
            )

    def next_steps() -> list[str]:
        if fail_count:
            return ["Fix the blocking item(s) above", "sb doctor", "sb home"]
        if not readiness.config_present or not readiness.vault_exists:
            return ["sb doctor --fix", "sb home", 'sb capture note "Remember this"']
        if readiness.vault_doc_count == 0:
            return ['sb capture note "Remember this"', "sb today", "sb ingest vault/"]
        if not readiness.promoted_knowledge_ready:
            return ["sb today", "sb inbox brief", "sb ingest vault/"]
        if not readiness.context_index_ready:
            return ["sb today", 'sb ask "What changed this week?"', "sb context index"]
        if readiness.recent_session_count > 0:
            return ["sb today", "sb inbox brief", "sb chat --resume"]
        return ["sb today", 'sb ask "What changed this week?"', "sb chat"]

    console.print()
    console.print(
        f"[bold]Summary:[/bold] {ok_count} ok, {warn_count} warning(s), {fail_count} failure(s)"
    )
    if all_ok and warn_count == 0:
        console.print("[bold green]All checks passed. Ready for everyday use.[/bold green]")
    elif all_ok:
        console.print(f"[bold yellow]Passed with {warn_count} warning(s).[/bold yellow]")
    else:
        console.print("[bold red]Some checks failed.[/bold red]")

    if fail_count and failure_hints:
        console.print("[dim]Fix first:[/dim]")
        for hint in _unique(failure_hints):
            console.print(f"[dim]  - {hint}[/dim]")

    steps = next_steps()
    if steps:
        console.print("[dim]Next:[/dim]")
        for step in steps:
            console.print(f"[dim]  - {step}[/dim]")
    if fail_count:
        raise typer.Exit(1)


def register(app: typer.Typer) -> None:
    @app.callback(invoke_without_command=True)
    def doctor_callback(
        ctx: typer.Context,
        verbose: bool = typer.Option(
            False, "--verbose", "-v", help="Show additional diagnostic info"
        ),
        fix: bool = typer.Option(
            False, "--fix", help="Create safe local scaffolding for config and vault."
        ),
    ) -> None:
        """Check your SecondBrain environment and show actionable fixes."""
        if ctx.invoked_subcommand is not None:
            return
        _run_doctor(verbose=verbose, fix=fix)

    @app.command("split-state")
    def split_state(
        apply_changes: bool = typer.Option(
            False,
            "--apply",
            help="Create the split DBs, migrate legacy events.db data, and archive it.",
        ),
        check_only: bool = typer.Option(
            False, "--check", help="Show split-state status without applying migration."
        ),
    ) -> None:
        """Inspect or apply the split state-database topology."""
        from brain.config import get_settings
        from brain.state import apply_split, split_check

        settings = get_settings()
        status = split_check(settings.paths.state_dir)
        mode = "apply" if apply_changes else "check"
        if not check_only and not apply_changes:
            check_only = True

        console.print(f"[bold]State Split ({mode})[/bold]\n")
        console.print(f"State dir: {status.state_dir}")
        console.print(f"Legacy DB: {status.legacy_db_path}")
        console.print(f"Split required: {'yes' if status.split_required else 'no'}")
        console.print(f"Split applied: {'yes' if status.split_applied else 'no'}")
        if status.legacy_tables:
            console.print(
                f"Legacy tables: {len(status.legacy_tables)} ([dim]{', '.join(status.legacy_tables[:12])}[/dim])"  # noqa: E501
            )
        if status.metadata:
            console.print(f"Metadata keys: {', '.join(sorted(status.metadata))}")

        if check_only and not apply_changes:
            return

        result = apply_split(settings.paths.state_dir)
        console.print("\n[green][OK][/green] Split migration applied")
        console.print(f"Archived legacy DB: {result['legacy_archive_path']}")
        console.print(f"Copied tables: {len(result['table_counts'])}")
