"""sb heartbeat — proactive daily briefing daemon.

Gathers data from all enabled connectors, synthesizes a briefing via LLM,
and writes it to vault/daily/YYYY-MM-DD.md.

Also installs/uninstalls a macOS LaunchAgent for scheduled runs.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timezone
from pathlib import Path

import typer

from brain.cli._factory import console, get_settings
from brain.cli.ops_cmd import build_ops_snapshot_payload
from brain.profile import load_profile

logger = logging.getLogger(__name__)

_LAUNCHAGENT_DIR = Path.home() / "Library" / "LaunchAgents"
_PLIST_TEMPLATE = """\
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>{label}</string>
    <key>ProgramArguments</key>
    <array>
        <string>{python}</string>
        <string>-m</string>
        <string>brain.cli</string>
        <string>heartbeat</string>
        <string>run</string>
    </array>
    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key>
        <integer>{hour}</integer>
        <key>Minute</key>
        <integer>{minute}</integer>
    </dict>
    <key>StandardOutPath</key>
    <string>{log_dir}/heartbeat.log</string>
    <key>StandardErrorPath</key>
    <string>{log_dir}/heartbeat.err</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>/usr/local/bin:/usr/bin:/bin:{venv_bin}</string>
        <key>SB_VAULT_DIR</key>
        <string>{vault_dir}</string>
    </dict>
    <key>WorkingDirectory</key>
    <string>{work_dir}</string>
</dict>
</plist>
"""


def register(app: typer.Typer) -> None:
    heartbeat_app = typer.Typer(
        help="Heartbeat — daily briefing from all connectors + LLM synthesis."
    )
    app.add_typer(heartbeat_app, name="heartbeat")

    @heartbeat_app.command("run")
    def run(
        dry_run: bool = typer.Option(False, "--dry-run", help="Gather data but skip LLM synthesis"),
        no_state: bool = typer.Option(False, "--no-state", help="Skip state diffing; always run"),
        quiet: bool = typer.Option(False, "--quiet", "-q", help="Suppress output"),
    ) -> None:
        """Run the heartbeat: gather + synthesize + write daily log.

        Collects data from all enabled connectors (Gmail, GCal, Apple Calendar),
        reads Antahkarana state, synthesizes a morning briefing via LLM,
        and writes it to vault/daily/YYYY-MM-DD.md.

        Examples::

            sb heartbeat run
            sb heartbeat run --dry-run
        """
        settings = get_settings()
        hb = settings.heartbeat

        data = _gather(settings, quiet=quiet)
        payload_hash = _hash_payload(data)

        if not no_state and _unchanged(payload_hash):
            if not quiet:
                console.print("[dim]Heartbeat: no change since last run — skipping[/dim]")
            return

        if dry_run or hb.dry_run:
            if not quiet:
                console.print("[yellow][DRY RUN] Gathered data:[/yellow]")
                console.print(json.dumps(data, indent=2, default=str)[:1000])
            return

        briefing = _synthesize(data, settings, quiet=quiet)
        _write_briefing(briefing, settings)
        _save_state(payload_hash)

        if not quiet:
            console.print(
                f"[green]Heartbeat complete — briefing written to vault/daily/{date.today().isoformat()}.md[/green]"  # noqa: E501
            )

    @heartbeat_app.command("install")
    def install(
        hour: int = typer.Option(7, "--hour", help="Hour to run (0-23)"),
        minute: int = typer.Option(0, "--minute", help="Minute to run (0-59)"),
    ) -> None:
        """Install the heartbeat as a macOS LaunchAgent.

        Schedules sb heartbeat run to run daily at the specified time.
        macOS only.

        Example::

            sb heartbeat install --hour 7 --minute 30
        """
        import subprocess
        import sys

        settings = get_settings()
        label = settings.heartbeat.launchagent_label
        python = sys.executable
        vault_dir = str(settings.paths.vault or Path.cwd() / "vault")
        work_dir = str(Path(__file__).resolve().parents[2])
        log_dir = str(Path.home() / "Library" / "Logs" / "SecondBrain")
        venv_bin = str(Path(python).parent)

        Path(log_dir).mkdir(parents=True, exist_ok=True)
        _LAUNCHAGENT_DIR.mkdir(parents=True, exist_ok=True)

        plist_path = _LAUNCHAGENT_DIR / f"{label}.plist"
        content = _PLIST_TEMPLATE.format(
            label=label,
            python=python,
            hour=hour,
            minute=minute,
            log_dir=log_dir,
            venv_bin=venv_bin,
            vault_dir=vault_dir,
            work_dir=work_dir,
        )
        plist_path.write_text(content, encoding="utf-8")
        console.print(f"[green]Wrote LaunchAgent plist: {plist_path}[/green]")

        try:
            subprocess.run(["launchctl", "load", str(plist_path)], check=True, capture_output=True)
            console.print(f"[green]LaunchAgent loaded: {label}[/green]")
            console.print(f"[dim]Heartbeat will run daily at {hour:02d}:{minute:02d}[/dim]")
        except subprocess.CalledProcessError as exc:
            console.print(f"[yellow]launchctl load failed: {exc.stderr.decode()}[/yellow]")
            console.print(f"[dim]Manually load with: launchctl load {plist_path}[/dim]")

    @heartbeat_app.command("uninstall")
    def uninstall() -> None:
        """Uninstall the heartbeat LaunchAgent.

        Example::

            sb heartbeat uninstall
        """
        import subprocess

        settings = get_settings()
        label = settings.heartbeat.launchagent_label
        plist_path = _LAUNCHAGENT_DIR / f"{label}.plist"

        if not plist_path.exists():
            console.print("[yellow]LaunchAgent not installed.[/yellow]")
            return

        try:
            subprocess.run(
                ["launchctl", "unload", str(plist_path)], check=False, capture_output=True
            )
        except Exception:
            pass
        plist_path.unlink()
        console.print(f"[yellow]LaunchAgent removed: {label}[/yellow]")

    @heartbeat_app.command("status")
    def status() -> None:
        """Show heartbeat status — last run, next scheduled run.

        Example::

            sb heartbeat status
        """
        state = _load_state()
        settings = get_settings()
        hb = settings.heartbeat

        last_run = state.get("last_run", "(never)")
        last_hash = state.get("last_hash", "")

        console.print("[bold]Heartbeat status[/bold]")
        console.print(f"  Enabled: {hb.enabled}")
        console.print(f"  Schedule: {hb.schedule}")
        console.print(f"  Last run: {last_run}")
        if last_hash:
            console.print(f"  Last hash: {last_hash[:8]}...")

        plist = _LAUNCHAGENT_DIR / f"{hb.launchagent_label}.plist"
        console.print(f"  LaunchAgent: {'installed' if plist.exists() else 'not installed'}")


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _gather(settings, *, quiet: bool = False) -> dict:
    """Collect data from all enabled connectors."""
    from brain.config import get_vault_dir
    from brain.daily.log import DailyLog
    from brain.habits.tracker import HabitsTracker
    from brain.profile import load_profile

    vault_root = get_vault_dir()
    data: dict = {
        "gathered_at": datetime.now(timezone.utc).isoformat(),
        "date": date.today().isoformat(),
    }

    # User profile
    profile = load_profile(vault_root)
    data["user"] = {"name": profile.display_name, "timezone": profile.timezone}

    # Habits
    try:
        tracker = HabitsTracker(vault_root)
        log = DailyLog(vault_root)
        data["habits"] = tracker.completion_summary(log.read())
    except Exception as exc:
        logger.debug("Habits gather failed: %s", exc)

    # Gmail
    if settings.connectors.gmail.enabled:
        try:
            from brain.connectors.gmail import GmailConnector

            gmail = GmailConnector.from_settings(settings.connectors.gmail)
            msgs = gmail.list_messages(max_results=10, query="is:unread")
            data["gmail_unread"] = len(msgs)
            if not quiet:
                console.print(f"[dim]  Gmail: {len(msgs)} unread[/dim]")
        except Exception as exc:
            logger.debug("Gmail gather failed: %s", exc)
            data["gmail_error"] = str(exc)

    # Google Calendar
    if settings.connectors.gcal.enabled:
        try:
            from brain.connectors.gcal import GCalConnector

            gcal = GCalConnector.from_settings(settings.connectors.gcal)
            events = gcal.list_all_calendars_events(days_ahead=1)
            data["today_events"] = [
                {"summary": e.summary, "start": e.start, "location": e.location} for e in events
            ]
            if not quiet:
                console.print(f"[dim]  GCal: {len(events)} event(s) today[/dim]")
        except Exception as exc:
            logger.debug("GCal gather failed: %s", exc)
            data["gcal_error"] = str(exc)

    # Apple Calendar (macOS)
    if settings.apple.enabled:
        try:
            from brain.connectors.apple_calendar import list_upcoming_events

            events = list_upcoming_events(days_ahead=1, settings=settings)
            data["apple_events"] = events[:10]
            if not quiet:
                console.print(f"[dim]  Apple Cal: {len(events)} event(s) today[/dim]")
        except Exception as exc:
            logger.debug("Apple Calendar gather failed: %s", exc)

    # Linear
    if settings.connectors.linear.enabled:
        try:
            from brain.connectors.linear import LinearConnector

            linear = LinearConnector.from_settings(settings.connectors.linear)
            issues = linear.list_issues(
                states=list(settings.connectors.linear.default_states),
                assignee_me=True,
                limit=10,
            )
            data["linear_issues"] = [
                {"id": i.identifier, "title": i.title, "state": i.state, "due": i.due_date}
                for i in issues
            ]
            if not quiet:
                console.print(f"[dim]  Linear: {len(issues)} open issue(s)[/dim]")
        except Exception as exc:
            logger.debug("Linear gather failed: %s", exc)

    # Asana
    if settings.connectors.asana.enabled:
        try:
            from brain.connectors.asana import AsanaConnector

            asana = AsanaConnector.from_settings(settings.connectors.asana)
            tasks = asana.list_my_tasks(
                workspace_gid=settings.connectors.asana.workspace_gid, limit=10
            )
            data["asana_tasks"] = [
                {"name": t.name, "due": t.due_on, "projects": t.project_names}
                for t in tasks
                if not t.completed
            ]
            if not quiet:
                console.print(f"[dim]  Asana: {len(tasks)} pending task(s)[/dim]")
        except Exception as exc:
            logger.debug("Asana gather failed: %s", exc)

    # Antahkarana — pending actions + active goals
    try:
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.contracts import LayerID

        stack = build_stack(str(settings.paths.antahkarana_db_path))

        karma = stack.get_handler(LayerID.KARMA)
        if karma:
            pending = karma.get_pending_actions(limit=5)
            data["pending_actions"] = [
                {"id": a.id[:8], "description": a.description, "due": a.due_date} for a in pending
            ]

        sankalpa = stack.get_handler(LayerID.SANKALPA)
        if sankalpa:
            goals = sankalpa.active_goals()
            data["active_goals"] = [
                {"title": g.title, "progress": f"{g.progress:.0%}", "priority": g.priority}
                for g in goals[:5]
            ]

        if not quiet and (data.get("pending_actions") or data.get("active_goals")):
            console.print(
                f"[dim]  Antahkarana: {len(data.get('pending_actions', []))} actions, "
                f"{len(data.get('active_goals', []))} goals[/dim]"
            )
    except Exception as exc:
        logger.debug("Antahkarana gather failed: %s", exc)

    # Expire stale drafts
    try:
        from brain.drafts.manager import DraftManager

        dm = DraftManager(
            vault_root=vault_root,
            active_dir=settings.drafts.active_dir,
            sent_dir=settings.drafts.sent_dir,
            expired_dir=settings.drafts.expired_dir,
            expiry_days=settings.drafts.expiry_days,
        )
        expired = dm.expire_stale()
        if expired and not quiet:
            console.print(f"[dim]  Drafts: expired {len(expired)} stale draft(s)[/dim]")
    except Exception as exc:
        logger.debug("Draft expiry failed: %s", exc)

    # Shared operator snapshot — proactive loops, approvals, decision watchlist
    try:
        snapshot = build_ops_snapshot_payload()
        data["operator_snapshot"] = snapshot
        data["recommended_actions"] = snapshot.get("recommended_actions", [])
        operator_context = snapshot.get("operator_context") or {}
        for key in (
            "stale_commitments",
            "dormant_projects",
            "decision_watchlist",
            "pending_governed_actions",
            "recent_denied_actions",
        ):
            if key in operator_context:
                data[key] = operator_context[key]
        if not quiet and (
            operator_context.get("stale_commitments")
            or operator_context.get("pending_governed_actions")
            or operator_context.get("decision_watchlist")
        ):
            console.print(
                "[dim]  Operator: "
                f"stale={len(operator_context.get('stale_commitments', []))} "
                f"pending={len(operator_context.get('pending_governed_actions', []))} "
                f"watch={len(operator_context.get('decision_watchlist', []))}[/dim]"
            )
    except Exception as exc:
        logger.debug("Operator snapshot gather failed: %s", exc)

    return data


def _synthesize(data: dict, settings, *, quiet: bool = False) -> str:
    """Use LLM to synthesize gathered data into a morning briefing."""
    context_json = json.dumps(data, indent=2, default=str)
    prompt = (
        "You are a personal assistant writing a morning briefing.\n"
        "Based on this data, write a concise, actionable morning briefing (4-6 bullet points or short paragraphs).\n"  # noqa: E501
        "Focus on: what matters today, pending habits, upcoming events, unread email priority.\n\n"
        f"Data:\n{context_json}"
    )

    try:
        from brain.cli._helpers import _get_provider

        provider = _get_provider(settings)
        if not quiet:
            console.status("Synthesizing briefing...")
        resp = provider.generate([{"role": "user", "content": prompt}])
        return resp.text.strip()
    except Exception as exc:
        logger.warning("LLM synthesis failed: %s — using deterministic fallback", exc)
        return _deterministic_briefing(data)


def _deterministic_briefing(data: dict) -> str:
    """Fallback briefing without LLM."""
    lines = [f"# Morning Briefing — {data.get('date', 'today')}\n"]

    if habits := data.get("habits"):
        done = habits.get("completed", 0)
        total = habits.get("total", 0)
        lines.append(f"- **Habits**: {done}/{total} complete")

    if events := data.get("today_events", []):
        lines.append(f"- **Events today**: {len(events)}")
        for e in events[:3]:
            lines.append(f"  - {e.get('start', '')[:16]} {e.get('summary', '')}")

    if (unread := data.get("gmail_unread")) is not None:
        lines.append(f"- **Gmail unread**: {unread}")

    if stale := data.get("stale_commitments", []):
        lines.append(f"- **Stale commitments**: {len(stale)}")
        for row in stale[:3]:
            lines.append(
                "  - "
                f"{row.get('title', '')} "
                f"(owner={row.get('owner') or '-'} overdue={row.get('days_overdue') or 0}d)"
            )

    if pending := data.get("pending_governed_actions", []):
        lines.append(f"- **Pending approvals**: {len(pending)}")
        for row in pending[:3]:
            lines.append(f"  - {row.get('action_type', '')}: {row.get('title', '')[:72]}")

    if watchlist := data.get("decision_watchlist", []):
        lines.append(f"- **Decision watchlist**: {len(watchlist)}")
        for row in watchlist[:3]:
            lines.append(
                "  - "
                f"{row.get('title', '')} "
                f"[{row.get('assessment', 'watch')}] "
                f"stale={row.get('stale_commitment_count', 0)} "
                f"pending={row.get('pending_action_count', 0)} "
                f"denied={row.get('denied_action_count', 0)}"
            )

    if recommendations := data.get("recommended_actions", []):
        lines.append("- **Recommended next steps**:")
        for row in recommendations[:3]:
            lines.append(f"  - {row.get('command', '')}")

    return "\n".join(lines)


def _write_briefing(briefing: str, settings) -> None:
    from brain.config import get_vault_dir
    from brain.daily.log import DailyLog

    vault_root = get_vault_dir()
    log = DailyLog(vault_root)
    log.replace_section("heartbeat", briefing)

    # Post to Slack if a briefing channel is configured
    _post_briefing_to_slack(briefing, settings, vault_root)


def _post_briefing_to_slack(briefing: str, settings, vault_root) -> None:
    """Post the briefing to Slack if configured and proactivity allows."""
    from brain.proactivity import ProactivityLevel, can_write_briefings

    level = ProactivityLevel(settings.proactivity.level)
    if not can_write_briefings(level):
        return

    profile = load_profile(vault_root)
    channel = profile.slack_briefing_channel or settings.connectors.slack.default_channel
    if not channel:
        return

    if not settings.connectors.slack.enabled:
        return

    try:
        from brain.connectors.slack import SlackConnector

        connector = SlackConnector.from_settings(settings.connectors.slack)
        # Slack has a 4000-char limit per block
        text = f"*Daily Briefing — {date.today().isoformat()}*\n\n{briefing[:3800]}"
        connector.send_message(channel, text)
        logger.info("Posted heartbeat briefing to Slack channel %s", channel)
    except Exception as exc:
        logger.warning("Failed to post heartbeat to Slack: %s", exc)


def _hash_payload(data: dict) -> str:
    import hashlib

    raw = json.dumps(data, sort_keys=True, default=str).encode()
    return hashlib.sha256(raw).hexdigest()


def _state_path() -> Path:
    return Path.home() / ".config" / "secondbrain" / "heartbeat_state.json"


def _load_state() -> dict:
    p = _state_path()
    if p.exists():
        try:
            return json.loads(p.read_text())
        except Exception:
            pass
    return {}


def _save_state(payload_hash: str) -> None:
    p = _state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    state = {
        "last_run": datetime.now(timezone.utc).isoformat(),
        "last_hash": payload_hash,
    }
    p.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _unchanged(payload_hash: str) -> bool:
    state = _load_state()
    return state.get("last_hash") == payload_hash
