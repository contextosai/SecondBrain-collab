"""CLI for the durable session log: seq-addressable replay and forking.

Commands:

    sb session-log items   <session_id> [--db PATH] [--json]
    sb session-log replay  <session_id> --last-seq N [--db PATH] [--json]
    sb session-log fork    <src> <dest> [--src-seq N] [--db PATH] [--json]
    sb session-log clear   <session_id> [--db PATH] [--yes]
    sb session-log tail    <session_id> [--db PATH] [--json]

Lives under ``sb session-log`` to keep clear of the existing ``sb sessions``
(which manages chat/bridge sessions). These commands operate directly on
:class:`brain.kernel.session.SQLiteSession`, so anything stored via the
kernel session API is reachable from the CLI for free.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import typer

from brain.kernel.execution_log import (
    ExecutionLogError,
    ExecutionState,
    SQLiteExecutionLog,
)
from brain.kernel.session import SessionForkError, SQLiteSession

app = typer.Typer(
    name="session-log",
    help="Durable session log — list/replay/fork items by seq.",
    no_args_is_help=True,
)


_DEFAULT_DB = ".secondbrain/sessions.sqlite"


def _open(session_id: str, db_path: str) -> SQLiteSession:
    path = Path(db_path).expanduser()
    return SQLiteSession(session_id, db_path=path)


def _fail(message: str, *, json_out: bool) -> "typer.Exit":
    if json_out:
        typer.echo(json.dumps({"ok": False, "error": message}, ensure_ascii=False))
    else:
        typer.secho(f"error: {message}", fg=typer.colors.RED, err=True)
    return typer.Exit(code=1)


def _emit_items(rows: list[tuple[int, dict]], *, json_out: bool) -> None:
    if json_out:
        typer.echo(
            json.dumps(
                [{"seq": seq, "item": item} for seq, item in rows],
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    if not rows:
        typer.echo("(no items)")
        return
    for seq, item in rows:
        role = item.get("role", "?")
        content = item.get("content")
        preview = json.dumps(content, ensure_ascii=False) if content is not None else ""
        if len(preview) > 200:
            preview = preview[:197] + "..."
        typer.secho(f"seq={seq} ", fg=typer.colors.CYAN, nl=False)
        typer.echo(f"[{role}] {preview}")


@app.command("items")
def items_cmd(
    session_id: str = typer.Argument(..., help="Session id to list items for."),
    db: str = typer.Option(_DEFAULT_DB, "--db", help="Path to the session SQLite file."),
    json_out: bool = typer.Option(False, "--json", help="Emit JSON instead of human output."),
) -> None:
    """List all items for a session in seq order."""
    session = _open(session_id, db)
    try:
        rows = asyncio.run(session.get_items_with_seq())
    finally:
        session.close()
    _emit_items(rows, json_out=json_out)


@app.command("replay")
def replay_cmd(
    session_id: str = typer.Argument(..., help="Session id to replay."),
    last_seq: int = typer.Option(
        ...,
        "--last-seq",
        help="Last seq the client saw; the log replays items strictly after this seq.",
    ),
    db: str = typer.Option(_DEFAULT_DB, "--db", help="Path to the session SQLite file."),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Replay items strictly after the given seq.

    Errors loudly if ``last_seq`` does not exist in the session — a
    silent "replay everything" on a typo would lose data.
    """
    session = _open(session_id, db)
    try:
        try:
            rows = asyncio.run(session.replay_after(last_seq))
        except SessionForkError as exc:
            raise _fail(str(exc), json_out=json_out)
    finally:
        session.close()
    _emit_items(rows, json_out=json_out)


@app.command("fork")
def fork_cmd(
    src: str = typer.Argument(..., help="Source session id."),
    dest: str = typer.Argument(..., help="Destination session id (must not already exist)."),
    src_seq: int = typer.Option(
        0,
        "--src-seq",
        help="Seq to fork at (inclusive). 0 means fork the whole history.",
    ),
    db: str = typer.Option(_DEFAULT_DB, "--db", help="Path to the session SQLite file."),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Fork a session at the given checkpoint into a new session id."""
    session = _open(src, db)
    try:
        try:
            result = asyncio.run(session.fork(dest, src_seq=src_seq))
        except SessionForkError as exc:
            raise _fail(str(exc), json_out=json_out)
    finally:
        session.close()

    if json_out:
        typer.echo(json.dumps({"ok": True, "session_id": result}, ensure_ascii=False))
    else:
        typer.secho(f"forked {src} -> {result}", fg=typer.colors.GREEN)


@app.command("clear")
def clear_cmd(
    session_id: str = typer.Argument(..., help="Session id to clear (irreversible)."),
    db: str = typer.Option(_DEFAULT_DB, "--db", help="Path to the session SQLite file."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the confirmation prompt."),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Delete all items for a session."""
    if not yes:
        typer.confirm(f"Clear session {session_id!r} (irreversible)?", abort=True)
    session = _open(session_id, db)
    try:
        asyncio.run(session.clear_session())
    finally:
        session.close()
    if json_out:
        typer.echo(json.dumps({"ok": True}, ensure_ascii=False))
    else:
        typer.secho(f"cleared {session_id}", fg=typer.colors.GREEN)


@app.command("tail")
def tail_cmd(
    session_id: str = typer.Argument(..., help="Session id to inspect."),
    db: str = typer.Option(_DEFAULT_DB, "--db", help="Path to the session SQLite file."),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Show the last item and whether the session is paused on a confirmation.

    Useful in scripts: the tail-based confirmation predicates
    (waits_for_confirmation, waits_for_user) are what an agent loop
    uses to decide whether to auto-advance.
    """
    from brain.kernel.confirmation import (
        has_confirmation_answer,
        waits_for_confirmation,
        waits_for_user,
    )

    session = _open(session_id, db)
    try:
        rows = asyncio.run(session.get_items_with_seq())
    finally:
        session.close()

    items = [it for _, it in rows]
    pending = waits_for_confirmation(items)
    paused = waits_for_user(items) is not None
    approved, _ = has_confirmation_answer(items)

    if json_out:
        payload = {
            "session_id": session_id,
            "item_count": len(rows),
            "paused_on_confirmation": pending is not None,
            "paused": paused,
            "last_answer_approved": approved if items else None,
            "last_item": ({"seq": rows[-1][0], "item": rows[-1][1]} if rows else None),
        }
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    if not rows:
        typer.echo("(no items)")
        return
    last_seq, last = rows[-1]
    typer.secho(f"last seq={last_seq} [{last.get('role', '?')}]: ", fg=typer.colors.CYAN, nl=False)
    typer.echo(json.dumps(last.get("content"), ensure_ascii=False))
    if pending is not None:
        typer.secho("status: paused (waiting on confirmation)", fg=typer.colors.YELLOW)
    elif paused:
        typer.secho("status: paused (last decision was decline)", fg=typer.colors.YELLOW)
    else:
        typer.echo("status: ready")


# ---------------------------------------------------------------------------
# Execution log commands — share the same SQLite file by default so a
# backup of one is a backup of both.
# ---------------------------------------------------------------------------


def _open_exec(db_path: str) -> SQLiteExecutionLog:
    return SQLiteExecutionLog(db_path=Path(db_path).expanduser())


def _state_colour(state: str) -> str:
    if state == ExecutionState.PENDING:
        return typer.colors.YELLOW
    if state == ExecutionState.COMPLETED:
        return typer.colors.GREEN
    if state == ExecutionState.FAILED:
        return typer.colors.RED
    return typer.colors.WHITE


@app.command("executions")
def executions_cmd(
    session_id: str = typer.Argument(..., help="Session id to list executions for."),
    db: str = typer.Option(_DEFAULT_DB, "--db", help="Path to the SQLite file."),
    pending_only: bool = typer.Option(
        False,
        "--pending-only",
        help="Only show executions still in PENDING state (i.e. resumable).",
    ),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """List pending (and optionally completed/failed) executions for a session.

    Use this after a crash to find resumable execs:

        sb session-log executions <session> --pending-only
    """
    log = _open_exec(db)
    try:
        if pending_only:
            pending = asyncio.run(log.find_pending(session_id))
            rows: list[tuple[str, str, str, float]] = [
                (p.exec_id, p.agent_id, ExecutionState.PENDING, p.started_at) for p in pending
            ]
        else:
            # Walk every distinct exec_id by replaying ``find_pending`` and
            # also picking up terminal states with a direct sweep.
            pending = asyncio.run(log.find_pending(session_id))
            pending_ids = {p.exec_id for p in pending}
            rows = [(p.exec_id, p.agent_id, ExecutionState.PENDING, p.started_at) for p in pending]
            # For terminal states we don't yet have a public "list all for
            # session", so use the internal connection. Keeping this here
            # rather than promoting it to the public API: terminal listing
            # is a CLI affordance, not a runtime concern.
            cur = log._conn.execute(  # noqa: SLF001 — intentional CLI peek
                "SELECT DISTINCT exec_id FROM execution_log WHERE session_id = ?",
                (session_id,),
            ).fetchall()
            for (exec_id,) in cur:
                if exec_id in pending_ids:
                    continue
                state = asyncio.run(log.latest_state(exec_id))
                first = log._conn.execute(  # noqa: SLF001
                    "SELECT agent_id, timestamp FROM execution_log "
                    "WHERE exec_id = ? ORDER BY rowid ASC LIMIT 1",
                    (exec_id,),
                ).fetchone()
                agent_id = first[0] if first else ""
                started_at = float(first[1]) if first else 0.0
                rows.append((exec_id, agent_id, state, started_at))
            rows.sort(key=lambda r: r[3])
    finally:
        asyncio.run(log.close())

    if json_out:
        typer.echo(
            json.dumps(
                [
                    {
                        "exec_id": eid,
                        "agent_id": agent,
                        "state": state,
                        "started_at": ts,
                    }
                    for eid, agent, state, ts in rows
                ],
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    if not rows:
        typer.echo("(no executions)")
        return
    for exec_id, agent_id, state, _ts in rows:
        typer.secho(f"{state:>10s}", fg=_state_colour(state), nl=False)
        typer.echo(f"  exec_id={exec_id}  agent={agent_id or '-'}")


@app.command("exec-status")
def exec_status_cmd(
    exec_id: str = typer.Argument(..., help="Execution id to inspect."),
    db: str = typer.Option(_DEFAULT_DB, "--db", help="Path to the SQLite file."),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Show the latest state for one execution.

    Returns an empty state ('') if the exec_id is unknown — handy for
    scripting ("did we ever start this?").
    """
    log = _open_exec(db)
    try:
        state = asyncio.run(log.latest_state(exec_id))
    finally:
        asyncio.run(log.close())
    if json_out:
        typer.echo(json.dumps({"exec_id": exec_id, "state": state}, ensure_ascii=False))
        return
    if not state:
        typer.echo(f"(unknown exec_id: {exec_id})")
        raise typer.Exit(code=1)
    typer.secho(state, fg=_state_colour(state))


@app.command("exec-events")
def exec_events_cmd(
    exec_id: str = typer.Argument(..., help="Execution id to dump events for."),
    db: str = typer.Option(_DEFAULT_DB, "--db", help="Path to the SQLite file."),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Replay every event for one execution, in append order.

    Useful for postmortems: see the agent_id, every input it received,
    every output it emitted, and the final state.
    """
    log = _open_exec(db)
    try:
        events = asyncio.run(log.events(exec_id))
    finally:
        asyncio.run(log.close())

    if json_out:
        typer.echo(json.dumps([ev.to_dict() for ev in events], ensure_ascii=False, indent=2))
        return
    if not events:
        typer.echo(f"(no events for {exec_id})")
        return
    for ev in events:
        typer.secho(f"{ev.state:>10s}", fg=_state_colour(ev.state), nl=False)
        suffix = ""
        if ev.agent_id:
            suffix += f"  agent={ev.agent_id}"
        if ev.session_id:
            suffix += f"  session={ev.session_id}"
        if ev.inputs:
            suffix += f"  inputs={len(ev.inputs)}"
        if ev.outputs:
            suffix += f"  outputs={len(ev.outputs)}"
        if ev.error:
            suffix += f"  error={ev.error!r}"
        typer.echo(suffix)


@app.command("resume-check")
def resume_check_cmd(
    exec_id: str = typer.Argument(..., help="Execution id to validate for resume."),
    agent_id: str = typer.Argument(..., help="Agent id that wants to resume it."),
    db: str = typer.Option(_DEFAULT_DB, "--db", help="Path to the SQLite file."),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Check whether ``agent_id`` can legitimately resume ``exec_id``.

    Errors loudly if the exec is already terminal or if it was started
    by a different agent — silently swapping agents would corrupt the
    transcript on resume.
    """
    log = _open_exec(db)
    try:
        try:
            ev = asyncio.run(log.resume_check(exec_id, agent_id))
        except ExecutionLogError as exc:
            raise _fail(str(exc), json_out=json_out)
    finally:
        asyncio.run(log.close())

    if json_out:
        typer.echo(
            json.dumps(
                {
                    "ok": True,
                    "exec_id": ev.exec_id,
                    "session_id": ev.session_id,
                    "agent_id": ev.agent_id,
                    "state": ev.state,
                },
                ensure_ascii=False,
            )
        )
    else:
        typer.secho(
            f"ok: {exec_id} is PENDING under agent={ev.agent_id} (session={ev.session_id or '-'})",
            fg=typer.colors.GREEN,
        )


@app.command("pending-sessions")
def pending_sessions_cmd(
    db: str = typer.Option(_DEFAULT_DB, "--db", help="Path to the SQLite file."),
    show_execs: bool = typer.Option(
        False,
        "--show-execs",
        help="Also list each pending exec_id under its session.",
    ),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """List sessions that have any PENDING execs.

    Daemon-startup pattern: scan once on boot, then drive recovery
    per session via ``sb session-log executions <id> --pending-only``
    + ``sb session-log resume-check`` (or via the Python API).
    """
    log = _open_exec(db)
    try:
        if show_execs:
            pending = asyncio.run(log.find_all_pending())
        else:
            session_ids = asyncio.run(log.find_pending_sessions())
            pending = []
    finally:
        asyncio.run(log.close())

    if show_execs:
        # Group by session_id, preserving the start-time order.
        groups: dict[str, list[dict]] = {}
        for p in pending:
            if not p.session_id:
                continue
            groups.setdefault(p.session_id, []).append(
                {
                    "exec_id": p.exec_id,
                    "agent_id": p.agent_id,
                    "started_at": p.started_at,
                }
            )

        if json_out:
            typer.echo(
                json.dumps(
                    [{"session_id": sid, "execs": rows} for sid, rows in groups.items()],
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return
        if not groups:
            typer.echo("(no pending sessions)")
            return
        for sid, rows in groups.items():
            typer.secho(f"session: {sid}", fg=typer.colors.CYAN)
            for row in rows:
                typer.echo(f"  exec_id={row['exec_id']}  agent={row['agent_id'] or '-'}")
        return

    if json_out:
        typer.echo(json.dumps({"session_ids": session_ids}, ensure_ascii=False))
        return
    if not session_ids:
        typer.echo("(no pending sessions)")
        return
    for sid in session_ids:
        typer.echo(sid)


@app.command("exec-tree")
def exec_tree_cmd(
    exec_id: str = typer.Argument(..., help="Root execution id; renders the spawn tree below."),
    db: str = typer.Option(_DEFAULT_DB, "--db", help="Path to the SQLite file."),
    max_depth: int = typer.Option(
        16,
        "--max-depth",
        help="Maximum tree depth to walk (defensive against malformed parent loops).",
    ),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Render the parent → child execution tree rooted at ``exec_id``.

    Each child exec is a separate :meth:`Runner.run` that named the
    parent in ``RunnerConfig.parent_exec_id``. Sub-runs spawned without
    setting that field show up as their own roots, not as children of
    anything — the linkage is opt-in.
    """
    log = _open_exec(db)
    seen: set[str] = set()

    async def _collect(node: str, depth: int) -> dict:
        if depth > max_depth or node in seen:
            return {"exec_id": node, "state": "?", "agent_id": "", "children": []}
        seen.add(node)
        state = await log.latest_state(node) or "?"
        events = await log.events(node)
        agent_id = next((ev.agent_id for ev in events if ev.agent_id), "")
        child_ids = await log.find_children(node)
        return {
            "exec_id": node,
            "state": state,
            "agent_id": agent_id,
            "children": [await _collect(c, depth + 1) for c in child_ids],
        }

    try:
        tree = asyncio.run(_collect(exec_id, 0))
    finally:
        asyncio.run(log.close())

    if json_out:
        typer.echo(json.dumps(tree, ensure_ascii=False, indent=2))
        return

    def _render(node: dict, prefix: str, is_last: bool, is_root: bool) -> None:
        if is_root:
            connector = ""
            child_prefix = ""
        else:
            connector = "└── " if is_last else "├── "
            child_prefix = prefix + ("    " if is_last else "│   ")
        line = f"{prefix}{connector}"
        typer.secho(f"{node['state']:>10s}", fg=_state_colour(node["state"]), nl=False)
        typer.echo(f"  {line}{node['exec_id']}  agent={node['agent_id'] or '-'}")
        children = node["children"]
        for i, child in enumerate(children):
            _render(child, child_prefix, i == len(children) - 1, is_root=False)

    _render(tree, prefix="", is_last=True, is_root=True)


def register(parent: typer.Typer) -> None:
    parent.add_typer(app, name="session-log")
